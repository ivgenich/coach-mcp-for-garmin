"""analyze_activity's swims: the lengths classed, the best efforts, the athlete's declared lengths and
the swim block."""

from __future__ import annotations

import math
import statistics
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import status_common as sc

from analyze_activity.rules import BEST_DISTANCES_M, FINS_LISTED, Missing, RULES
from analyze_activity.laps import _miss, _pace, _r


# --- swims ------------------------------------------------------------------------------------------------------


def _speed(length: Mapping[str, Any]) -> Optional[float]:
    s, m = length.get("seconds"), length.get("meters")
    return m / s if s and m and s > 0 and m > 0 else None


def _pool_m(laps: Sequence[Mapping[str, Any]], given: Optional[float]) -> Optional[float]:
    if given:
        return float(given)
    values = [float(x["meters"]) for lap in laps for x in lap["lengths"] if x.get("active") and x.get("meters")]
    return statistics.median(values) if values else None


def swim_sets(laps: Sequence[Mapping[str, Any]]) -> List[List[int]]:
    """Runs of active laps (lap numbers) of one distance, the rests between them under swim_set_rest_max_s."""
    sets: List[List[int]] = []
    current: List[int] = []
    last_m: Optional[float] = None
    rest = 0.0
    for lap in laps:
        meters = sc.num(lap.get("meters")) or 0.0
        active = meters > 0 and any(x.get("active") for x in lap.get("lengths") or [{"active": True}])
        if not active:
            rest += float(lap.get("seconds") or 0.0)
            continue
        if current and last_m is not None and abs(meters - last_m) < 0.5 and rest <= RULES["swim_set_rest_max_s"]:
            current.append(lap["n"])
        else:
            if len(current) >= 2:
                sets.append(current)
            current = [lap["n"]]
        last_m, rest = meters, 0.0
    if len(current) >= 2:
        sets.append(current)
    return sets


def classify_lengths(laps: Sequence[Dict[str, Any]], missing: Missing) -> List[Dict[str, Any]]:
    """Every length with its lap, class and markers (the rules in the module docstring), in order."""
    rows: List[Dict[str, Any]] = []
    for lap in laps:
        for length in lap.get("lengths") or []:
            row = dict(length, lap=lap["n"], cls="rest", kick=False, error=False)
            if length.get("active"):
                row["cls"] = "drill" if length.get("stroke") == "drill" else "normal"
            rows.append(row)
    kick_max = RULES["kick_strokes_max"]
    ref: Dict[str, Tuple[float, float]] = {}
    for stroke in sorted({r["stroke"] for r in rows if r["cls"] == "normal" and r["stroke"]}):
        pool = [
            r
            for r in rows
            if r["cls"] == "normal" and r["stroke"] == stroke and (r.get("strokes") or 0) > kick_max and _speed(r)
        ]
        if len(pool) < RULES["median_min_lengths"]:
            _miss(
                missing,
                f"swim.fins_check.{stroke}",
                f"fewer than {RULES['median_min_lengths']} {stroke} lengths with strokes for a median",
            )
            continue
        ref[stroke] = (
            statistics.median([float(_speed(r) or 0.0) for r in pool]),
            statistics.median([float(r["strokes"]) for r in pool]),
        )
    if any(r["cls"] == "normal" and not r.get("stroke") for r in rows):
        _miss(missing, "swim.fins_check.unknown_stroke", "Garmin gave no stroke type for some lengths")
    loose: List[Dict[str, Any]] = []
    for r in rows:
        if r["cls"] != "normal":
            continue
        strokes = r.get("strokes")
        if strokes is not None and strokes <= kick_max:
            r["kick"] = True
            continue
        if r.get("stroke") not in ref or strokes is None or _speed(r) is None:
            continue
        med_speed, med_strokes = ref[r["stroke"]]
        speed = float(_speed(r) or 0.0)
        if speed >= RULES["length_error_fast_ratio"] * med_speed or (
            speed <= RULES["length_error_slow_ratio"] * med_speed
            and strokes >= RULES["length_error_strokes_ratio"] * med_strokes
        ):
            r["error"] = True
            continue
        if speed >= RULES["fins_speed_ratio"] * med_speed:
            if strokes <= RULES["fins_strokes_ratio"] * med_strokes:
                r["cls"] = "fins_suspected"
            elif strokes <= RULES["fins_set_strokes_ratio"] * med_strokes:
                loose.append(r)
    lap_set = {n: i for i, group in enumerate(swim_sets(laps)) for n in group}
    for r in loose:
        group = lap_set.get(r["lap"])
        strict = sum(1 for x in rows if x["cls"] == "fins_suspected" and lap_set.get(x["lap"]) == group)
        if group is not None and strict >= RULES["fins_set_min_strict"]:
            r["cls"] = "fins_suspected"
            r["by_set"] = True
    return rows


def _per25(value: float, meters: float) -> float:
    return value * 25.0 / meters


def best_normal_s(rows: Sequence[Mapping[str, Any]], pool_m: float, target: float) -> Optional[float]:
    """The fastest time (s) for `target` m over consecutive normal lengths of one lap (no fins, drill, kick, rest or
    length-error length), scaled to `target` when the pool does not divide it; None when no run of lengths covers
    it, or when the pool is more than 10% off a whole number of lengths. get_metric_trend's swim best efforts use
    it too, so the trend and this answer give the same number."""
    k = max(1, int(round(target / pool_m)))
    if abs(k * pool_m - target) > 0.1 * target:
        return None
    best: Optional[float] = None
    by_lap: Dict[int, List[Mapping[str, Any]]] = {}
    for r in rows:
        by_lap.setdefault(r["lap"], []).append(r)
    for items in by_lap.values():
        for i in range(len(items) - k + 1):
            window = items[i : i + k]
            if all(w["cls"] == "normal" and not w["kick"] and not w["error"] and w.get("seconds") for w in window):
                total = math.fsum(float(w["seconds"]) for w in window) * target / (k * pool_m)
                best = total if best is None or total < best else best
    return best


def _best(rows: Sequence[Mapping[str, Any]], pool_m: float) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for target in BEST_DISTANCES_M:
        k = max(1, int(round(target / pool_m)))
        if abs(k * pool_m - target) > 0.1 * target:
            continue
        out[str(target)] = _r(best_normal_s(rows, pool_m, target), 1)
    return out


# A declared class (activity_feedback.LENGTH_CLASSES) -> the length's class here.
_DECLARED = {"normal": "normal", "fins": "fins", "drill": "drill", "rest": "rest", "kick": "kick"}


def apply_feedback(rows: List[Dict[str, Any]], feedback: Mapping[str, Any], missing: Missing) -> Dict[str, Any]:
    """The athlete's classes over the rules' (module docstring), in place; the swim block's "feedback" part.
    feedback: {"equipment": [...] or None, "over": {length number: declared class}}. Equipment None: none was
    declared (the suspicion stays); []: the athlete declared no equipment (the suspicion clears)."""
    given = feedback.get("equipment")
    equipment: Optional[List[str]] = None if given is None else list(given)
    over: Mapping[Any, str] = feedback.get("over") or {}
    numbers = {r.get("n") for r in rows}
    applied = cleared = 0
    ignored = [n for n in over if n not in numbers]
    for r in rows:
        declared = over.get(r.get("n"))
        if declared in _DECLARED:
            if not r.get("active") and declared != "rest":
                ignored.append(r["n"])
                continue
            r.update(cls=_DECLARED[declared], kick=False, error=False, src="declared")
            r.pop("by_set", None)
            applied += 1
        elif r["cls"] == "fins_suspected" and equipment is not None and "fins" in equipment:
            r.update(cls="fins", src="declared")
        elif r["cls"] == "fins_suspected" and equipment is not None:
            r.update(cls="normal", src="declared")
            cleared += 1
    if ignored:
        _miss(
            missing,
            "swim.feedback.lengths_override",
            f"{len(ignored)} declared length(s) left out: no such length, or a length with no distance (only rest)",
        )
    part: Dict[str, Any] = {
        "lengths_declared": applied,
        "fins": "declared"
        if any(r["cls"] == "fins" for r in rows)
        else "suspected"
        if any(r["cls"] == "fins_suspected" for r in rows)
        else None,
    }
    if cleared:
        part["fins_suspected_cleared"] = cleared
        why = "Declared: no equipment" if not equipment else "Equipment logged without fins"
        part["note"] = f"{why}: {cleared} length(s) that looked like fins count as normal."
    return part


def normal_stats(
    rows: Sequence[Mapping[str, Any]], pool: float, stroke: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """The statistics of the normal lengths (of one stroke, or all): count, median time, strokes and SWOLF per
    25 m; None without a normal length. The swim block and get_metric_trend both read them from here."""
    clean = [
        r
        for r in rows
        if r["cls"] == "normal"
        and not r["kick"]
        and not r["error"]
        and r.get("seconds")
        and (stroke is None or r.get("stroke") == stroke)
    ]
    if not clean:
        return None
    times = [_per25(float(r["seconds"]), pool) for r in clean]
    with_strokes = [r for r in clean if r.get("strokes") is not None]
    out: Dict[str, Any] = {
        "lengths": len(clean),
        "median_s_per_25m": round(statistics.median(times), 1),
        "median_strokes_per_25m": None,
        "median_swolf_25m": None,
    }
    if with_strokes:
        out["median_strokes_per_25m"] = round(
            statistics.median([_per25(float(r["strokes"]), pool) for r in with_strokes]), 1
        )
        out["median_swolf_25m"] = round(
            statistics.median([_per25(float(r["seconds"]) + float(r["strokes"]), pool) for r in with_strokes]), 1
        )
    return out


def swim_block(
    laps: Sequence[Dict[str, Any]],
    pool_given: Optional[float],
    missing: Missing,
    feedback: Optional[Mapping[str, Any]] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """(the swim block, every length's row) of a pool swim; `feedback` (apply_feedback) only with a record."""
    rows = classify_lengths(laps, missing)
    declared = apply_feedback(rows, feedback, missing) if feedback is not None else None
    pool = _pool_m(laps, pool_given)
    classes = ("normal", "fins_suspected", "drill", "rest") + (("fins", "kick") if declared is not None else ())
    counts = {c: sum(1 for r in rows if r["cls"] == c) for c in classes}
    block: Dict[str, Any] = {
        "pool_m": _r(pool, 2),
        "lengths": counts,
        "kick_suspected": sum(1 for r in rows if r["kick"]),
        "length_error_suspected": sum(1 for r in rows if r["error"]),
        "normal": None,
        "fins_suspected": [
            {"n": r.get("n"), "lap": r["lap"], "s": _r(r.get("seconds"), 1), "strokes": _r(r.get("strokes"))}
            for r in rows
            if r["cls"] == "fins_suspected"
        ][:FINS_LISTED],
    }
    if declared is not None:
        block["feedback"] = declared
    if not rows:
        _miss(missing, "swim.lengths", "Garmin gave no pool lengths for this swim")
        return block, rows
    if pool is None:
        _miss(missing, "swim.pool_m", "Garmin gave no pool length")
        return block, rows
    normal = normal_stats(rows, pool)
    if normal is None:
        _miss(missing, "swim.normal", "no normal length to measure")
        return block, rows
    normal["best_s"] = _best(rows, pool)
    if normal["median_strokes_per_25m"] is None:
        _miss(missing, "swim.normal.median_strokes_per_25m", "Garmin gave no stroke counts")
    block["normal"] = normal
    return block, rows


# The yard pools (20, 25, 33 1/3 and 50 yd) in metres: a set's rep in such a pool is named in yards.
YARD_POOLS_M = (18.288, 22.86, 30.48, 45.72)
YARD_M = 0.9144


def pool_unit(pool_m: Optional[float]) -> str:
    """ "yd" for a yard pool (YARD_POOLS_M, within 2 cm), else "m"."""
    if pool_m and any(abs(float(pool_m) - y) <= 0.02 for y in YARD_POOLS_M):
        return "yd"
    return "m"


def _rep_distance(meters: float, unit: str) -> str:
    """ "100 m", or "100 yd" for 91.44 m in a yard pool."""
    return f"{int(round(meters / YARD_M))} yd" if unit == "yd" else f"{int(round(meters))} m"


def swim_set_rows(
    laps: Sequence[Dict[str, Any]], rows: Sequence[Mapping[str, Any]], pool_m: Optional[float] = None
) -> List[Dict[str, Any]]:
    """One row per swim set: reps, rep distance (in yards in a yard pool), its first and last lap, mean time and
    pace, spread and fade (s), HR drift, and how many of its lengths are fins_suspected."""
    unit = pool_unit(pool_m)
    by_n = {lap["n"]: lap for lap in laps}
    out = []
    for i, group in enumerate(swim_sets(laps), 1):
        items = [by_n[n] for n in group]
        secs = [float(x["seconds"]) for x in items if x.get("seconds")]
        meters = float(items[0].get("meters") or 0.0)
        row: Dict[str, Any] = {
            "set": i,
            "reps": len(items),
            "rep": _rep_distance(meters, unit),
            "first_lap": group[0],
            "last_lap": group[-1],
            "mean_s": _r(math.fsum(secs) / len(secs), 1) if secs else None,
            "pace_100m": _pace(meters * len(secs) / math.fsum(secs), 100.0) if secs and meters else None,
            "spread_s": _r(max(secs) - min(secs), 1) if secs else None,
            "fade_s": _r(float(items[-1]["seconds"]) - float(items[0]["seconds"]), 1)
            if items[0].get("seconds") and items[-1].get("seconds")
            else None,
            "hr_drift": _r(items[-1]["hr"] - items[0]["hr"]) if items[0].get("hr") and items[-1].get("hr") else None,
            "fins_suspected": sum(1 for r in rows if r["lap"] in group and r["cls"] == "fins_suspected"),
        }
        out.append(row)
    return out
