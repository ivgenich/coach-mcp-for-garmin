"""analyze_activity's intervals: the work laps, each rep against its target, the sets and their rows."""

from __future__ import annotations

import math
import statistics
from fractions import Fraction
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import daily_status as ds
import status_common as sc

from analyze_activity.rules import Missing, RULES, _EASY, _GARMIN_EASY_INTENSITY
from analyze_activity.laps import _miss, _pace, _r


# --- intervals --------------------------------------------------------------------------------------------------


def rep_target(
    step: Mapping[str, Any], sport: str, ftp: Optional[float]
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """(target {kind, low, high, mid} in the lap metric's unit, or None; why there is none)."""
    for label, kind, _mid, unit in ds.step_ranges(dict(step)):
        low, high = ds.step_range_bounds(dict(step), label)
        if low is None or high is None:
            continue
        if kind == "power":
            if unit == "percent":
                if ftp is None:
                    return None, "the target is in % of threshold power and no threshold power is known"
                low, high = low * ftp / 100.0, high * ftp / 100.0
            return {"kind": "power", "low": low, "high": high}, None
        if kind == "pace":
            return {"kind": "speed", "low": low, "high": high}, None
        if kind == "HR":
            if unit == "percent":
                return None, "the target is in % of max HR"
            return {"kind": "hr", "low": low, "high": high}, None
    return None, "the step has no target range (no target, or a zone number)"


def _metric_of(lap: Mapping[str, Any], kind: str) -> Optional[float]:
    return {"power": lap.get("power"), "speed": lap.get("speed"), "hr": lap.get("hr")}.get(kind)


def band(actual: float, low: float, high: float) -> str:
    if low <= actual <= high:
        return "in_range"
    margin = (low + high) / 2.0 * RULES["band_near_pct"] / 100.0
    return "near" if low - margin <= actual <= high + margin else "off"


def _otsu_split(values: Sequence[float]) -> Optional[float]:
    """The cut between two groups of values with the largest between-group variance, or None. One pass over the
    sorted values: the sums are exact (Fraction), so each rounds to what math.fsum of the group gives."""
    xs = sorted(values)
    count = len(xs)
    if count < 2:
        return None
    total = sum(map(Fraction, xs), Fraction(0))
    below = Fraction(0)
    best, cut = -1.0, None
    for i in range(1, count):
        below += Fraction(xs[i - 1])
        if xs[i] <= xs[i - 1]:
            continue
        score = i * (count - i) * (float(total - below) / (count - i) - float(below) / i) ** 2
        if score > best:
            best, cut = score, (xs[i - 1] + xs[i]) / 2.0
    return cut


def _similar(a: Optional[float], b: Optional[float]) -> bool:
    if a is None or b is None or a <= 0 or b <= 0:
        return False
    return bool(abs(a - b) <= max(a, b) * RULES["similar_rep_pct"] / 100.0)


def _same_shape(first: Mapping[str, Any], lap: Mapping[str, Any], sport: str) -> bool:
    """Similar duration, or (not a ride: a ride's distance follows its speed) similar distance."""
    if _similar(first.get("seconds"), lap.get("seconds")):
        return True
    return sport != "bike" and _similar(first.get("meters"), lap.get("meters"))


def _unlinked_kind(laps: Sequence[Mapping[str, Any]], sport: str) -> str:
    if sport == "bike" and any(lap.get("power") for lap in laps):
        return "power"
    return "speed"


def work_laps(laps: Sequence[Mapping[str, Any]], kind: str) -> List[bool]:
    """Which laps of an unlinked activity are work (the rule in the module docstring)."""
    usable = [
        (i, _metric_of(lap, kind))
        for i, lap in enumerate(laps)
        if (lap.get("seconds") or 0) >= RULES["min_lap_s"] and _metric_of(lap, kind)
    ]
    work = [False] * len(laps)
    values = [v for _, v in usable if v is not None]
    cut = _otsu_split(values)
    if cut is not None:
        hi = [v for v in values if v > cut]
        lo = [v for v in values if v <= cut]
        if lo and hi and (math.fsum(hi) / len(hi)) >= RULES["unlinked_split_ratio"] * (math.fsum(lo) / len(lo)):
            for i, v in usable:
                work[i] = v is not None and v > cut
            return work
    for i, _ in usable:
        work[i] = True
    return work


def _group_sets(reps: List[Dict[str, Any]], laps: Sequence[Mapping[str, Any]], sport: str) -> None:
    """Number the sets of consecutive similar reps in place (rep["set"]; None for a rep alone)."""
    by_n = {lap["n"]: lap for lap in laps}
    groups: List[List[Dict[str, Any]]] = []
    for rep in reps:
        if groups:
            first = groups[-1][0]
            same_target = (first["target"] or {}).get("low") == (rep["target"] or {}).get("low") and (
                first["target"] or {}
            ).get("high") == (rep["target"] or {}).get("high")
            if same_target and _same_shape(by_n[first["lap"]], by_n[rep["lap"]], sport):
                groups[-1].append(rep)
                continue
        groups.append([rep])
    number = 0
    for group in groups:
        if len(group) >= 2:
            number += 1
        for rep in group:
            rep["set"] = number if len(group) >= 2 else None


def _rep_label(lap: Mapping[str, Any], step: Optional[Mapping[str, Any]], sport: str) -> str:
    end = (step or {}).get("end_condition")
    value = sc.num((step or {}).get("end_condition_value"))
    if end == "distance" and value:
        return f"{int(round(value))} m"
    if end == "time" and value:
        return f"{int(round(value))} s"
    if sport in ("run", "swim") and lap.get("meters"):
        return f"{int(round(float(lap['meters'])))} m"
    return f"{int(round(float(lap.get('seconds') or 0)))} s"


def _show(value: Optional[float], kind: str, sport: str) -> Any:
    """A lap metric as the answer shows it: watts, bpm, pace m:ss (run per km, swim per 100 m), ride km/h."""
    if value is None:
        return None
    if kind == "speed":
        if sport == "bike":
            return round(value * 3.6, 1)
        return _pace(value, 100.0 if sport == "swim" else 1000.0)
    return int(round(value))


def unit_of(kind: str, sport: str) -> str:
    if kind == "speed":
        return {"bike": "km/h", "swim": "min/100m"}.get(sport, "min/km")
    return {"power": "W", "hr": "bpm"}[kind]


def intervals(
    laps: Sequence[Dict[str, Any]],
    steps: Sequence[Optional[Dict[str, Any]]],
    sport: str,
    ftp: Optional[float],
    linked: bool,
    missing: Missing,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """(reps, sets) of a run, ride or other activity (the rules in the module docstring)."""
    reps: List[Dict[str, Any]] = []
    no_target: Dict[str, List[int]] = {}
    if linked:
        for lap, step in zip(laps, steps):
            if step is None or str(step.get("type") or "").lower() in _EASY:
                continue
            target: Optional[Dict[str, Any]]
            why: Optional[str]
            if "_resolved" in step:  # derive(): the target as the extract stored it
                target, why = step["_resolved"], "the step has no target range"
            else:
                target, why = rep_target(step, sport, ftp)
            kind = target["kind"] if target else _unlinked_kind(laps, sport)
            rep = _rep_row(lap, step, target, kind, sport)
            if target is None:
                no_target.setdefault(why or "no target", []).append(lap["n"])
            reps.append(rep)
    else:
        kind = _unlinked_kind(laps, sport)
        intensities = {lap.get("intensity") for lap in laps}
        if len(intensities - {None}) > 1:
            work = [str(lap.get("intensity") or "") not in _GARMIN_EASY_INTENSITY for lap in laps]
        else:
            work = work_laps(laps, kind)
        for lap, is_work in zip(laps, work):
            if is_work:
                reps.append(_rep_row(lap, None, None, kind, sport))
        if reps:
            _miss(missing, "reps.target", "no planned workout is linked to this activity, so no rep has a target")
    if no_target:
        _miss(missing, "reps.target", "; ".join(f"{_laps_text(n)}: {why}" for why, n in no_target.items()))
    no_actual = [rep["lap"] for rep in reps if rep["actual"] is None]
    if no_actual:
        _miss(missing, "reps.actual", f"{_laps_text(no_actual)}: Garmin gave no value of the rep's measure")
    _group_sets(reps, laps, sport)
    return reps, _set_rows(reps, sport)


def scaled_share(
    laps: Sequence[Mapping[str, Any]], steps: Sequence[Optional[Mapping[str, Any]]], ftp: Optional[float]
) -> Optional[int]:
    """The share (whole %) of their power targets that a ride's laps have in common, when it is far from 100: the
    trainer app then ran the workout with another FTP, or at another intensity, than the targets were made for, so
    no lap can be judged by them. None otherwise. It takes scaled_min_laps laps with a power target, easy ones too,
    targets that differ by scaled_min_target_ratio, and scaled_min_share of the laps within scaled_tolerance_pct of the
    median share, and more than scaled_min_outside_share of them outside their own range: a rider who keeps to the low
    end of wide ranges is in range, and one who misses the hard laps still meets the easy ones, and is not taken for this."""
    shares, middles, outside = [], [], 0
    for lap, step in zip(laps, steps):
        if step is None:
            continue
        target = step["_resolved"] if "_resolved" in step else rep_target(step, "bike", ftp)[0]
        value = _metric_of(lap, "power")
        if target is None or target["kind"] != "power" or value is None or not value > 0:
            continue
        middle = (target["low"] + target["high"]) / 2.0
        if middle > 0:
            shares.append(value / middle)
            middles.append(middle)
            outside += not target["low"] <= value <= target["high"]
    if len(shares) < RULES["scaled_min_laps"] or max(middles) < min(middles) * RULES["scaled_min_target_ratio"]:
        return None
    median, tolerance = statistics.median(shares), RULES["scaled_tolerance_pct"] / 100.0
    if round(abs(median - 1.0), 9) <= tolerance or outside <= len(shares) * RULES["scaled_min_outside_share"]:
        return None
    close = sum(1 for share in shares if abs(share - median) <= median * tolerance)
    return int(round(median * 100.0)) if close >= len(shares) * RULES["scaled_min_share"] else None


def without_verdicts(reps: Sequence[Dict[str, Any]], sets: Sequence[Dict[str, Any]]) -> None:
    """Take pct and the bands out of the reps and sets judged by power: the targets stay, as planned, with no verdict. A
    rep with a heart-rate target keeps its own."""
    for rep in reps:
        if rep["kind"] == "power":
            rep["pct"] = rep["band"] = None
    for row in sets:
        if row["unit"] == unit_of("power", "bike"):
            row["pct"] = row["bands"] = None


def _laps_text(numbers: Sequence[int], shown: int = 10) -> str:
    """ "laps 3, 5, 7" (the first `shown`, then "and N more")."""
    text = "lap" + ("s " if len(numbers) > 1 else " ") + ", ".join(str(n) for n in numbers[:shown])
    return text + (f" and {len(numbers) - shown} more" if len(numbers) > shown else "")


def _rep_row(
    lap: Mapping[str, Any], step: Optional[Mapping[str, Any]], target: Optional[Dict[str, Any]], kind: str, sport: str
) -> Dict[str, Any]:
    value = _metric_of(lap, kind)
    if value is not None and not value > 0:
        value = None  # a speed, power or heart rate of 0 is no value (a FIT lap without its sensor)
    row: Dict[str, Any] = {
        "lap": lap["n"],
        "set": None,
        "rep": _rep_label(lap, step, sport),
        "kind": kind,
        "s": _r(lap.get("seconds"), 1),
        "m": _r(lap.get("meters")),
        "_value": value,
        "_target": target,
        "target": None,
        "actual": _show(value, kind, sport),
        "pct": None,
        "band": None,
        "hr": _r(lap.get("hr")),
        "hr_max": _r(lap.get("hr_max")),
    }
    if target is not None:
        low, high = target["low"], target["high"]
        # a pace range: low is the slower pace (Garmin's lower speed)
        row["target"] = {"low": _show(low, kind, sport), "high": _show(high, kind, sport)}
        if value is not None:
            row["pct"] = int(round(value / ((low + high) / 2.0) * 100.0))
            row["band"] = band(value, low, high)
    return row


def _set_rows(reps: Sequence[Dict[str, Any]], sport: str) -> List[Dict[str, Any]]:
    rows = []
    numbers = sorted({r["set"] for r in reps if r["set"] is not None})
    for number in numbers:
        group = [r for r in reps if r["set"] == number]
        kind = group[0]["kind"]
        values = [r["_value"] for r in group if r["_value"] is not None]
        target = group[0]["_target"]
        row: Dict[str, Any] = {
            "set": number,
            "reps": len(group),
            "rep": group[0]["rep"],
            "first_lap": group[0]["lap"],
            "last_lap": group[-1]["lap"],
            "unit": unit_of(kind, sport),
            "target": group[0]["target"],
            "mean": None,
            "pct": None,
            "bands": None,
            "spread": None,
            "fade_pct": None,
            "hr_drift": None,
        }
        if values:
            mean = math.fsum(values) / len(values)
            row["mean"] = _show(mean, kind, sport)
            spread = max(values) - min(values)
            if kind == "speed" and sport != "bike":
                # pace spread in seconds per km (run) or per 100 m (swim)
                per = 100.0 if sport == "swim" else 1000.0
                row["spread"] = _r(per / min(values) - per / max(values))
                row["spread_unit"] = "s"
            else:
                row["spread"] = _r(spread * (3.6 if kind == "speed" else 1.0), 1 if kind == "speed" else 0)
            first, last = group[0]["_value"], group[-1]["_value"]
            if first and last:
                row["fade_pct"] = round((first - last) / first * 100.0, 1)
            if target is not None:
                row["pct"] = int(round(mean / ((target["low"] + target["high"]) / 2.0) * 100.0))
                counts = {"in_range": 0, "near": 0, "off": 0}
                for r in group:
                    if r["band"]:
                        counts[r["band"]] += 1
                row["bands"] = counts
        if group[0]["hr"] is not None and group[-1]["hr"] is not None:
            row["hr_drift"] = group[-1]["hr"] - group[0]["hr"]
        rows.append(row)
    return rows
