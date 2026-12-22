"""analyze_activity's activity and its laps: the small number helpers, the activity's facts, the laps
from Garmin's splits and their match to the planned workout's steps."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import daily_status as ds
import garmin_lists as gl
import status_common as sc

from analyze_activity.rules import LAPS_MAX, LENGTHS_MAX, Missing, RULES, _DATE_RE, _STROKES, _TYPE_KEY_RE


def _bad(detail: str) -> sc.BadArgument:
    return sc.BadArgument(f"Invalid input: {detail}. Fix the arguments and call the tool again.")


def _miss(missing: Missing, field: str, reason: str) -> None:
    if not any(m["field"] == field for m in missing):
        missing.append({"field": field, "reason": reason})


def _pos(value: Any) -> Optional[float]:
    v = sc.num(value)
    return float(v) if v is not None and 0 < v <= sc.INT_MAX else None


def _nonneg(value: Any) -> Optional[float]:
    """A number of 0 or more (an ascent of 0 m is a real 0, not unknown), else None."""
    v = sc.num(value)
    return float(v) if v is not None and 0 <= v <= sc.INT_MAX else None


def _load(value: Any) -> Optional[float]:
    """A training load: 0 is a load (a short easy activity), a negative or missing one is not."""
    v = sc.num(value)
    return float(v) if v is not None and 0 <= v <= sc.INT_MAX else None


def _r(value: Optional[float], nd: int = 0) -> Any:
    return None if value is None else sc.rnd(value, nd)


def _pace(speed: Optional[float], per_m: float) -> Optional[str]:
    """m/s -> "m:ss" per `per_m` metres."""
    if speed is None or speed <= 0:
        return None
    seconds = int(round(per_m / speed))
    return f"{seconds // 60}:{seconds % 60:02d}"


def _word(value: Any) -> Optional[str]:
    """Garmin's word for a stroke or an intensity, lower-case; None for none and for anything that is no text."""
    return value.lower() or None if isinstance(value, str) else None


def _date10(value: Any) -> Optional[str]:
    text = str(value or "")[:10]
    return text if _DATE_RE.fullmatch(text) else None


# --- the activity and its laps --------------------------------------------------------------------------------


def activity_facts(raw: Any) -> Dict[str, Any]:
    """Type key, sport, local date and start, and the totals from get_activity's answer. No name or note."""
    a: Dict[str, Any] = raw if isinstance(raw, dict) else {}
    summary = a.get("summaryDTO")
    s: Dict[str, Any] = summary if isinstance(summary, dict) else a
    key = str(sc.dig(a, "activityTypeDTO", "typeKey") or sc.dig(a, "activityType", "typeKey") or "").lower()
    key = key if _TYPE_KEY_RE.fullmatch(key) else "other"
    start = str(s.get("startTimeLocal") or a.get("startTimeLocal") or "")
    day = _date10(start)
    clock = start[11:16] if day and re.fullmatch(r"\d{2}:\d{2}", start[11:16]) else None
    sport = sc.sport_group(key)
    meters = _pos(s.get("distance"))
    duration, moving = _pos(s.get("duration")), _pos(s.get("movingDuration"))
    totals: Dict[str, Any] = {
        "duration_min": _r(duration / 60.0 if duration else None, 1),
        "moving_min": _r(moving / 60.0 if moving else None, 1),
        ("distance_m" if sport == "swim" else "distance_km"): (
            _r(meters) if sport == "swim" else _r(meters / 1000.0 if meters else None, 2)
        ),
        "avg_hr": _r(_pos(s.get("averageHR"))),
        "max_hr": _r(_pos(s.get("maxHR"))),
        "load": _r(_pos(s.get("activityTrainingLoad")), 1),
    }
    if sport == "bike":
        totals["avg_power"] = _r(_pos(s.get("averagePower")))
        totals["np"] = _r(_pos(s.get("normalizedPower")))
    return {
        "type": key,
        "sport": sport,
        "pool": sport == "swim" and "open_water" not in key,
        "date": day,
        "start_local": clock,
        "totals": totals,
        "workout_id": sc.path_int_id(sc.dig(a, "metadataDTO", "associatedWorkoutId")),
    }


def type_unreadable(activity: Any) -> bool:
    """True when the activity's type is there and is no text: the sport is then not known, not "other"."""
    a = activity if isinstance(activity, dict) else {}
    kinds = [a[name] for name in ("activityTypeDTO", "activityType") if not gl.absent(a.get(name))]
    keys = [kind.get("typeKey") if isinstance(kind, dict) else kind for kind in kinds]
    return any(not isinstance(kind, dict) for kind in kinds) or any(
        key is not None and not isinstance(key, str) for key in keys
    )


# A lap's and a pool length's numbers in Garmin's splits.
_LAP_NUMBERS = (
    "duration",
    "distance",
    "averageMovingSpeed",
    "averageSpeed",
    "averagePower",
    "averageHR",
    "maxHR",
    "wktStepIndex",
)
_LENGTH_NUMBERS = ("duration", "distance", "totalNumberOfStrokes", "averageHR")


def _odd_row(row: Any, numbers: Sequence[str], text: str) -> bool:
    """True for a lap or length that is no object, or holds something else than a number or text where one belongs."""
    if not isinstance(row, dict):
        return True
    words = row.get(text)
    return any(gl.odd_number(row.get(key)) for key in numbers) or (words is not None and not isinstance(words, str))


def _numbers_text(noun: str, numbers: Sequence[int], shown: int = 10) -> str:
    text = noun + ("s " if len(numbers) > 1 else " ") + ", ".join(str(n) for n in numbers[:shown])
    return text + (f" and {len(numbers) - shown} more" if len(numbers) > shown else "")


def lap_gaps(raw: Any) -> Missing:
    """The "missing" rows for laps and pool lengths of Garmin's splits that hold a value that cannot be read (it
    reads as none, laps_from_splits) or that are past LAPS_MAX and LENGTHS_MAX (not read at all)."""
    found = raw.get("lapDTOs") if isinstance(raw, dict) else None
    items = found if isinstance(found, list) else []
    laps: List[int] = []
    lengths: List[int] = []
    count = 0
    for n, lap in enumerate(items[:LAPS_MAX], 1):
        rows = lap.get("lengthDTOs") if isinstance(lap, dict) else None
        if _odd_row(lap, _LAP_NUMBERS, "intensityType") or not (gl.absent(rows) or isinstance(rows, list)):
            laps.append(n)
        for length in rows if isinstance(rows, list) else []:
            count += 1
            if count <= LENGTHS_MAX and _odd_row(length, _LENGTH_NUMBERS, "swimStroke"):
                lengths.append(count)
    why_laps = [f"only the first {LAPS_MAX} of {len(items)} laps were read"] if len(items) > LAPS_MAX else []
    if laps:
        why_laps.append(f"{_numbers_text('lap', laps)}: Garmin sent a value that could not be read, left out here")
    why = [f"only the first {LENGTHS_MAX} of {count} lengths were read"] if count > LENGTHS_MAX else []
    if lengths:
        why.append(
            f"{_numbers_text('length', lengths)}: Garmin sent a value that could not be read, so the counts and "
            "medians are without it"
        )
    rows = (("laps", why_laps), ("swim.lengths", why))
    return [{"field": field, "reason": "; ".join(reasons)} for field, reasons in rows if reasons]


def _length_from_splits(raw: Mapping[str, Any], n: int) -> Dict[str, Any]:
    meters = _nonneg(raw.get("distance"))
    stroke = _word(raw.get("swimStroke"))
    active = meters is not None and meters > 0
    return {
        "n": n,
        "seconds": _pos(raw.get("duration")),
        "meters": meters if active else 0.0,
        "strokes": _nonneg(raw.get("totalNumberOfStrokes")) if active else None,
        "stroke": stroke if active and stroke in _STROKES else None,
        "active": active,
        "hr": _pos(raw.get("averageHR")),
    }


def laps_from_splits(raw: Any) -> Optional[List[Dict[str, Any]]]:
    """Garmin's splits answer (lapDTOs) -> laps, in lap order; None when it has no lap list. A lap or length that
    is no object keeps its number with no value in it, so the numbers of the others stay Garmin's (lap_gaps). At
    most LAPS_MAX laps and LENGTHS_MAX lengths in all: the rules' work grows with them."""
    items = raw.get("lapDTOs") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return None
    laps = []
    count = 0
    for i, item in enumerate(items[:LAPS_MAX]):
        lap = item if isinstance(item, dict) else {}
        index = _nonneg(lap.get("wktStepIndex"))
        lengths = []
        rows = lap.get("lengthDTOs")
        for length in rows[: LENGTHS_MAX - count] if isinstance(rows, list) else []:
            count += 1
            lengths.append(_length_from_splits(length if isinstance(length, dict) else {}, count))
        laps.append(
            {
                "n": i + 1,
                "seconds": _pos(lap.get("duration")),
                "meters": None if gl.odd_number(lap.get("distance")) else sc.num(lap.get("distance")),
                "speed": _pos(lap.get("averageMovingSpeed")) or _pos(lap.get("averageSpeed")),
                "power": _pos(lap.get("averagePower")),
                "hr": _pos(lap.get("averageHR")),
                "hr_max": _pos(lap.get("maxHR")),
                "step_index": int(index) if index is not None and index == int(index) else None,
                "intensity": _word(lap.get("intensityType")),
                "lengths": lengths,
            }
        )
    return laps


# --- laps and workout steps -----------------------------------------------------------------------------------


def _agrees(lap: Mapping[str, Any], step: Mapping[str, Any]) -> Optional[bool]:
    """Whether a lap's duration or distance fits its step's end condition; None when the step has none."""
    end, value = step.get("end_condition"), sc.num(step.get("end_condition_value"))
    actual = lap.get("seconds") if end == "time" else lap.get("meters") if end == "distance" else None
    if value is None or value <= 0 or actual is None:
        return None
    margin = max(
        float(RULES["step_order_tolerance_s"]) if end == "time" else 0.0,
        value * RULES["step_order_tolerance_pct"] / 100.0,
    )
    return bool(abs(float(actual) - value) <= margin)


def match_steps(
    laps: Sequence[Mapping[str, Any]],
    curated: Optional[Dict[str, Any]] = None,
    fit_steps: Optional[Sequence[Dict[str, Any]]] = None,
) -> Tuple[List[Optional[Dict[str, Any]]], Optional[str]]:
    """(the step of each lap or None, how: "step_index", "lap_order" or None when they do not meet)."""
    none: List[Optional[Dict[str, Any]]] = [None] * len(laps)
    indexed = [lap.get("step_index") for lap in laps]
    if fit_steps:
        if any(i is not None for i in indexed):
            steps = [fit_steps[i] if i is not None and i < len(fit_steps) else None for i in indexed]
            steps = [s if s is not None and s.get("type") != "repeat" else None for s in steps]
            if sum(s is not None for s in steps) >= RULES["step_order_min_share"] * len(laps):
                return steps, "step_index"
        return none, None
    if curated is None:
        return none, None
    if any(i is not None for i in indexed):
        best: Tuple[int, int, List[Optional[Dict[str, Any]]]] = (-1, -1, none)
        for name in ("fit", "garmin"):  # fit first: it wins a tie
            table = ds.step_index_maps(curated)[name]
            steps = [table.get(i) if i is not None else None for i in indexed]
            placed = sum(s is not None for s in steps)
            fits = sum(1 for lap, s in zip(laps, steps) if s is not None and _agrees(lap, s))
            if (placed, fits) > best[:2]:
                best = (placed, fits, steps)
        if best[0] >= RULES["step_order_min_share"] * len(laps):
            return best[2], "step_index"
        return none, None
    run = ds.executed_steps(curated)
    if not run:
        return none, None
    body = list(laps)
    if len(body) == len(run) + 1 and (body[-1].get("seconds") or 0) <= RULES["step_order_tail_lap_max_s"]:
        body = body[:-1]
    if len(body) != len(run):
        return none, None
    checks = [_agrees(lap, step) for lap, step in zip(body, run)]
    known = [c for c in checks if c is not None]
    if not known or sum(known) < RULES["step_order_min_share"] * len(known):
        return none, None
    return list(run) + [None] * (len(laps) - len(run)), "lap_order"
