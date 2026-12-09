"""analyze_activity: one activity's intervals, sets and swim lengths, computed on the server.

"How was today's swim?" or "did I hit my intervals?" would otherwise send a chat model through a large splits
answer, where it counts lengths and averages laps itself. This tool does that arithmetic with fixed rules
(ANALYSIS_RULES_VERSION) and answers small: the model only explains. Read-only and stateless: Garmin reads only,
no database, nothing written, and the daily rules are untouched.

Garmin calls (each through status_common.fetch_all, under launch.py's call guard): the activity first, alone, so
a login or rate-limit failure stops there; then in parallel the laps (full mode: Garmin's splits; key mode: the
activity's own FIT file, analyze_fit), the calendar of the activity's day (full mode), the sport's threshold, and
the context (at most 3 calls: last night's sleep, readiness in full mode, the day before's activities); last the
planned workout's steps, when the calendar links one.

Rules (fixed; every value used is in "thresholds_used", a value Garmin did not give is null and listed in
"missing" with its reason, never estimated):

Workout link. The calendar entry of the activity's local day whose associatedActivityId is this activity; else
the one entry of the same sport that day with no activity linked (two or more: no link, listed). Laps meet steps
by the step number Garmin puts on each lap (wktStepIndex; daily_status.step_index_maps, the ordering that places
more laps), else by order when the laps and the steps run in step (Zwift writes one lap per block): as many laps
as steps run (a last lap under step_order_tail_lap_max_s may be extra), and at least step_order_min_share of the
timed or measured steps within step_order_tolerance_pct (or step_order_tolerance_s) of their lap. In key mode the
FIT file's own workout steps, by the lap's step number.

Intervals (runs, rides and other sports). A rep is a lap whose step is not a warm-up, cool-down, recovery or rest.
Its target is the step's own range (daily_status.step_ranges, primary target first): watts (a % FTP range times
the FTP), speed for pace, bpm for heart rate; a zone number or a % max HR range is no target here. Actual: the
lap's average power, moving speed or heart rate, as the target. pct = actual / target midpoint x 100 (whole); band:
in_range inside Garmin's own range, near outside by at most band_near_pct of the midpoint, else off. Avg and max
HR per rep. Without a link: laps of at least min_lap_s split into work and easy by the lap metric (power on a ride
with power, else speed) at the largest gap between two groups (Otsu), only when the work group's mean is at least
unlinked_split_ratio times the easy group's; else every lap is work. Every rep of an unlinked activity has a null
target (never invented) and its set gets no pct or band.

Sets. Consecutive reps (easy laps between them allowed) with the same target and a duration or distance within
similar_rep_pct of the first rep's (a ride: duration only) form a set (2 reps or more). Per set: mean, spread (max - min), fade = first
minus last as a percent of the first (positive: the last rep was lower in power or slower) and HR drift = last
rep's avg HR minus the first's.

Swims (pool). Each length is rest (no distance: an idle length), drill (Garmin's stroke type is drill: the
athlete's Drill Log; never inferred), or else normal or fins_suspected. Per stroke, the reference is the median
speed and median strokes of its active, non-drill lengths with more than kick_strokes_max strokes, when there are
at least median_min_lengths of them (else no fins check for that stroke, listed). A length is
length_error_suspected (Garmin missed or added a turn) at length_error_fast_ratio x the median speed or more, or
at length_error_slow_ratio or less with length_error_strokes_ratio x the median strokes or more; kick_suspected
with kick_strokes_max strokes or fewer. Both stay "normal" but count in no statistic. fins_suspected: speed at
least fins_speed_ratio x the median AND strokes at most fins_strokes_ratio x the median; in a set (a run of laps
of one distance, rests under swim_set_rest_max_s) that holds fins_set_min_strict such lengths, also a length
passing the speed test with strokes at most fins_set_strokes_ratio x the median. Always "suspected": a guess
from speed and strokes. Normal lengths only: median time and strokes per 25 m (the pool length normalised:
x 25 / pool metres, 25 yd pools too), SWOLF per 25 m (time + strokes), the best 25, 50 and 100 m from
consecutive normal lengths of one lap (scaled to the distance when the pool does not divide it). A swim's HR
from the wrist (no strap in the FIT file; not known in full mode, so assumed) carries the flag
wrist_hr_in_water_low_confidence.

Thresholds. A ride: Garmin's cycling FTP; a run: Garmin's lactate threshold pace and HR; a pool swim: the swim
threshold pace plan_swim.estimate_threshold gives from the pool swims of the 8 weeks to the activity (that
estimate uses whole-swim pace, so lengths with fins count in it). Each with its date and source.

Context. Last night's sleep (the night filed under the activity's day), the morning's readiness (full mode), and
the day before's activities and load.

concise: totals, set rows (at most concise_sets_max), the blocks, flags and missing, about 1,500 tokens at most.
detailed adds every rep, or every length of a swim (at most detailed_rows_max rows).

Names, notes and descriptions typed in Garmin never reach the answer; only numbers, type keys and dates do.
"""

from __future__ import annotations

import datetime as dt
import math
import re
import statistics
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import daily_status as ds
import mcp2_compat
import status_common as sc

ANALYSIS_RULES_VERSION = 1

RULES: Dict[str, Any] = {
    "band_near_pct": 5.0,
    "min_lap_s": 10.0,
    "unlinked_split_ratio": 1.25,
    "similar_rep_pct": 10.0,
    "step_order_tolerance_pct": 15.0,
    "step_order_tolerance_s": 5.0,
    "step_order_min_share": 0.8,
    "step_order_tail_lap_max_s": 60.0,
    "swim_set_rest_max_s": 180.0,
    "median_min_lengths": 8,
    "kick_strokes_max": 2,
    "fins_speed_ratio": 1.3,
    "fins_strokes_ratio": 0.70,
    "fins_set_strokes_ratio": 0.75,
    "fins_set_min_strict": 2,
    "length_error_fast_ratio": 1.9,
    "length_error_slow_ratio": 0.55,
    "length_error_strokes_ratio": 1.6,
    "concise_sets_max": 12,
    "detailed_rows_max": 300,
}
# The rules each kind of answer reports in thresholds_used.
_RULES_INTERVALS = ("band_near_pct", "min_lap_s", "unlinked_split_ratio", "similar_rep_pct")
_RULES_SWIM = (
    "swim_set_rest_max_s",
    "median_min_lengths",
    "kick_strokes_max",
    "fins_speed_ratio",
    "fins_strokes_ratio",
    "fins_set_strokes_ratio",
    "fins_set_min_strict",
    "length_error_fast_ratio",
    "length_error_slow_ratio",
    "length_error_strokes_ratio",
)
_RULES_STEP_ORDER = (
    "step_order_tolerance_pct",
    "step_order_tolerance_s",
    "step_order_min_share",
    "step_order_tail_lap_max_s",
)
FORMATS = ("concise", "detailed")
# A concise answer stays under this many tokens (the tests count len(json) / CHARS_PER_TOKEN).
CONCISE_MAX_TOKENS = 1500
CHARS_PER_TOKEN = 3.0
CALL_TIMEOUT_S = 30.0
DEADLINE_S = 45.0
SWIM_HISTORY_WEEKS = 8
_EASY = frozenset(("warmup", "cooldown", "recovery", "recover", "rest"))
_GARMIN_EASY_INTENSITY = frozenset(("warmup", "cooldown", "recovery", "rest"))
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_TYPE_KEY_RE = re.compile(r"[a-z][a-z0-9_]{0,59}")
_STROKES = frozenset(("freestyle", "backstroke", "breaststroke", "butterfly", "drill", "mixed", "im"))
BEST_DISTANCES_M = (25, 50, 100)
# The swim block lists at most this many fins_suspected lengths (lengths.fins_suspected counts them all).
FINS_LISTED = 10

Missing = List[Dict[str, str]]


def _bad(detail: str) -> sc.BadArgument:
    return sc.BadArgument(f"Invalid input: {detail}. Fix the arguments and call the tool again.")


def _miss(missing: Missing, field: str, reason: str) -> None:
    if not any(m["field"] == field for m in missing):
        missing.append({"field": field, "reason": reason})


def _pos(value: Any) -> Optional[float]:
    v = sc.num(value)
    return float(v) if v is not None and v > 0 else None


def _r(value: Optional[float], nd: int = 0) -> Any:
    return None if value is None else sc.rnd(value, nd)


def _pace(speed: Optional[float], per_m: float) -> Optional[str]:
    """m/s -> "m:ss" per `per_m` metres."""
    if speed is None or speed <= 0:
        return None
    seconds = int(round(per_m / speed))
    return f"{seconds // 60}:{seconds % 60:02d}"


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


def _length_from_splits(raw: Mapping[str, Any], n: int) -> Dict[str, Any]:
    meters = sc.num(raw.get("distance"))
    stroke = str(raw.get("swimStroke") or "").lower() or None
    active = meters is not None and meters > 0
    return {
        "n": n,
        "seconds": _pos(raw.get("duration")),
        "meters": meters if active else 0.0,
        "strokes": sc.num(raw.get("totalNumberOfStrokes")) if active else None,
        "stroke": stroke if active and stroke in _STROKES else None,
        "active": active,
        "hr": _pos(raw.get("averageHR")),
    }


def laps_from_splits(raw: Any) -> Optional[List[Dict[str, Any]]]:
    """Garmin's splits answer (lapDTOs) -> laps, in lap order; None when it has no lap list."""
    items = raw.get("lapDTOs") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return None
    laps = []
    count = 0
    for i, lap in enumerate(x for x in items if isinstance(x, dict)):
        index = sc.num(lap.get("wktStepIndex"))
        lengths = []
        for length in lap.get("lengthDTOs") or []:
            if isinstance(length, dict):
                count += 1
                lengths.append(_length_from_splits(length, count))
        laps.append(
            {
                "n": i + 1,
                "seconds": _pos(lap.get("duration")),
                "meters": sc.num(lap.get("distance")),
                "speed": _pos(lap.get("averageMovingSpeed")) or _pos(lap.get("averageSpeed")),
                "power": _pos(lap.get("averagePower")),
                "hr": _pos(lap.get("averageHR")),
                "hr_max": _pos(lap.get("maxHR")),
                "step_index": int(index) if index is not None and index >= 0 and index == int(index) else None,
                "intensity": str(lap.get("intensityType") or "").lower() or None,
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
                    return None, "the target is in % FTP and Garmin gave no FTP"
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
    """The cut between two groups of values with the largest between-group variance, or None."""
    xs = sorted(values)
    if len(xs) < 2:
        return None
    best, cut = -1.0, None
    for i in range(1, len(xs)):
        lo, hi = xs[:i], xs[i:]
        m0, m1 = math.fsum(lo) / len(lo), math.fsum(hi) / len(hi)
        score = len(lo) * len(hi) * (m1 - m0) ** 2
        if score > best and xs[i] > xs[i - 1]:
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


def _laps_text(numbers: Sequence[int], shown: int = 10) -> str:
    """ "laps 3, 5, 7" (the first `shown`, then "and N more")."""
    text = "lap" + ("s " if len(numbers) > 1 else " ") + ", ".join(str(n) for n in numbers[:shown])
    return text + (f" and {len(numbers) - shown} more" if len(numbers) > shown else "")


def _rep_row(
    lap: Mapping[str, Any], step: Optional[Mapping[str, Any]], target: Optional[Dict[str, Any]], kind: str, sport: str
) -> Dict[str, Any]:
    value = _metric_of(lap, kind)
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
            "laps": [group[0]["lap"], group[-1]["lap"]],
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


def _best(rows: Sequence[Mapping[str, Any]], pool_m: float) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for target in BEST_DISTANCES_M:
        k = max(1, int(round(target / pool_m)))
        if abs(k * pool_m - target) > 0.1 * target:
            continue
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
        out[str(target)] = _r(best, 1)
    return out


def swim_block(
    laps: Sequence[Dict[str, Any]], pool_given: Optional[float], missing: Missing
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """(the swim block, every length's row) of a pool swim."""
    rows = classify_lengths(laps, missing)
    pool = _pool_m(laps, pool_given)
    counts = {c: sum(1 for r in rows if r["cls"] == c) for c in ("normal", "fins_suspected", "drill", "rest")}
    block: Dict[str, Any] = {
        "pool_m": _r(pool, 2),
        "lengths": counts,
        "kick_suspected": sum(1 for r in rows if r["kick"]),
        "length_error_suspected": sum(1 for r in rows if r["error"]),
        "normal": None,
        "fins_suspected": [
            {"lap": r["lap"], "s": _r(r.get("seconds"), 1), "strokes": _r(r.get("strokes"))}
            for r in rows
            if r["cls"] == "fins_suspected"
        ][:FINS_LISTED],
    }
    if not rows:
        _miss(missing, "swim.lengths", "Garmin gave no pool lengths for this swim")
        return block, rows
    if pool is None:
        _miss(missing, "swim.pool_m", "Garmin gave no pool length")
        return block, rows
    clean = [r for r in rows if r["cls"] == "normal" and not r["kick"] and not r["error"] and r.get("seconds")]
    if not clean:
        _miss(missing, "swim.normal", "no normal length to measure")
        return block, rows
    times = [_per25(float(r["seconds"]), pool) for r in clean]
    with_strokes = [r for r in clean if r.get("strokes") is not None]
    normal: Dict[str, Any] = {
        "lengths": len(clean),
        "median_s_per_25m": round(statistics.median(times), 1),
        "median_strokes_per_25m": None,
        "median_swolf_25m": None,
        "best_s": _best(rows, pool),
    }
    if with_strokes:
        normal["median_strokes_per_25m"] = round(
            statistics.median([_per25(float(r["strokes"]), pool) for r in with_strokes]), 1
        )
        normal["median_swolf_25m"] = round(
            statistics.median([_per25(float(r["seconds"]) + float(r["strokes"]), pool) for r in with_strokes]), 1
        )
    else:
        _miss(missing, "swim.normal.median_strokes_per_25m", "Garmin gave no stroke counts")
    block["normal"] = normal
    return block, rows


def swim_set_rows(laps: Sequence[Dict[str, Any]], rows: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """One row per swim set: reps, rep distance, mean time and pace, spread and fade (s), HR drift, and how many
    of its lengths are fins_suspected."""
    by_n = {lap["n"]: lap for lap in laps}
    out = []
    for i, group in enumerate(swim_sets(laps), 1):
        items = [by_n[n] for n in group]
        secs = [float(x["seconds"]) for x in items if x.get("seconds")]
        meters = float(items[0].get("meters") or 0.0)
        row: Dict[str, Any] = {
            "set": i,
            "reps": len(items),
            "rep": f"{int(round(meters))} m",
            "laps": [group[0], group[-1]],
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


# --- thresholds and context -------------------------------------------------------------------------------------


def thresholds_block(sport: str, raw: Mapping[str, Any], missing: Missing) -> Dict[str, Any]:
    """The sport's threshold(s), each {value, date, source}; null and listed when Garmin gave none."""
    out: Dict[str, Any] = {}
    if sport == "bike":
        ftp_raw = raw.get("ftp")
        records = ftp_raw if isinstance(ftp_raw, list) else [ftp_raw]
        rec = next((r for r in records if isinstance(r, dict) and _pos(r.get("functionalThresholdPower"))), None)
        if rec is None:
            out["ftp_w"] = None
            _miss(missing, "thresholds.ftp_w", raw.get("ftp_why") or "Garmin gave no cycling FTP")
        else:
            out["ftp_w"] = {
                "value": _r(_pos(rec.get("functionalThresholdPower"))),
                "date": _date10(rec.get("calendarDate")),
                "source": "garmin_cycling_ftp",
            }
    elif sport == "run":
        shr = sc.dig(raw.get("lactate"), "speed_and_heart_rate")
        shr = shr if isinstance(shr, dict) else {}
        speed = ds.lt_speed_mps(shr.get("speed"))
        hr = _pos(shr.get("heartRate"))
        date = _date10(shr.get("calendarDate"))
        why = raw.get("lactate_why") or "Garmin gave no lactate threshold"
        out["lt_pace"] = (
            {"value": ds.pace_min_km(speed), "unit": "min/km", "date": date, "source": "garmin_lactate_threshold"}
            if speed
            else None
        )
        out["lt_hr"] = {"value": _r(hr), "date": date, "source": "garmin_lactate_threshold"} if hr else None
        if not speed:
            _miss(missing, "thresholds.lt_pace", why)
        if not hr:
            _miss(missing, "thresholds.lt_hr", why)
    elif sport == "swim" and raw.get("swim_estimate") is not None:
        pace_s, used = raw["swim_estimate"]
        if pace_s is None:
            out["swim_threshold_pace"] = None
            _miss(missing, "thresholds.swim_threshold_pace", f"too few pool swims of 800 m or more in 8 weeks ({used})")
        else:
            out["swim_threshold_pace"] = {
                "value": f"{int(pace_s) // 60}:{int(pace_s) % 60:02d}",
                "unit": "min/100m",
                "date": raw.get("swim_date"),
                "source": "estimate_from_pool_swims_8_weeks",
                "swims_used": used,
                "includes_fins_lengths": True,
            }
    elif sport == "swim":
        out["swim_threshold_pace"] = None
        _miss(missing, "thresholds.swim_threshold_pace", raw.get("swim_why") or "the swim list could not be read")
    return out


def swim_estimate(activities: Any, day: dt.date) -> Tuple[Optional[float], int]:
    """plan_swim.estimate_threshold over the pool swims of the weeks to `day` (plan_tools.swim_activities)."""
    import plan_swim
    import plan_tools

    return plan_swim.estimate_threshold(plan_tools.swim_activities(activities, day), day)


def context_block(day: str, raw: Mapping[str, Any], missing: Missing, key_mode: bool) -> Dict[str, Any]:
    out: Dict[str, Any] = {"sleep": None, "readiness": None, "previous_day": None}
    dto = ds.night(raw.get("sleep"), day)
    if dto is None:
        _miss(missing, "context.sleep", raw.get("sleep_why") or "Garmin has no synced sleep for that night")
    else:
        secs = sc.num(dto.get("sleepTimeSeconds"))
        out["sleep"] = {
            "date": day,
            "hours": round(float(secs) / 3600.0, 1) if secs else None,
            "score": _r(_pos(sc.dig(dto, "sleepScores", "overall", "value"))),
        }
    if key_mode:
        _miss(missing, "context.readiness", sc.NOT_WITH_KEY)
    else:
        snap = ds.morning_snapshot(ds.readiness_snapshots(raw.get("readiness"), day))
        if snap is None:
            _miss(missing, "context.readiness", raw.get("readiness_why") or "Garmin has no readiness for that morning")
        else:
            level = str(snap.get("level") or "").upper()
            out["readiness"] = {
                "score": _r(_pos(snap.get("score"))),
                "level": level if re.fullmatch(r"[A-Z_]{1,20}", level) else None,
            }
    prev = raw.get("previous")
    if not isinstance(prev, list):
        _miss(
            missing, "context.previous_day", raw.get("previous_why") or "the day before's activities could not be read"
        )
    else:
        loads = [_pos(a.get("activityTrainingLoad")) for a in prev if isinstance(a, dict)]
        out["previous_day"] = {
            "date": (dt.date.fromisoformat(day) - dt.timedelta(days=1)).isoformat(),
            "activities": len(loads),
            "load": _r(math.fsum(x for x in loads if x), 1) if loads and all(loads) else (0 if not loads else None),
        }
        if loads and not all(loads):
            _miss(missing, "context.previous_day.load", "Garmin gave no load for some of that day's activities")
    return out


# --- the answer -------------------------------------------------------------------------------------------------


def _clean_rep(rep: Mapping[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in rep.items() if not k.startswith("_") and k != "kind"}


def analysis_from(inputs: Mapping[str, Any], response_format: str = "concise") -> Dict[str, Any]:
    """The answer from what the Garmin calls gave (pure; the tests call it). inputs: activity (get_activity's
    answer), activity_id (the shown id), laps (normalised, or None), source ("splits" or "fit"), workout (curated
    or None), workout_why, fit_steps, pool_m, hr_strap (True, False or None: not known), key_mode, thresholds
    (raw), context (raw), missing (from the calls)."""
    missing: Missing = [dict(m) for m in inputs.get("missing") or []]
    facts = activity_facts(inputs.get("activity"))
    sport, laps = facts["sport"], inputs.get("laps")
    flags: List[str] = []
    out: Dict[str, Any] = {
        "kind": "activity_analysis",
        "rules_version": ANALYSIS_RULES_VERSION,
        "format": response_format,
        "activity": {
            "id": inputs.get("activity_id"),
            "type": facts["type"],
            "sport": sport,
            "date": facts["date"],
            "start_local": facts["start_local"],
            "laps": len(laps) if isinstance(laps, list) else None,
            "source": inputs.get("source"),
        },
        "totals": facts["totals"],
    }
    for key, value in facts["totals"].items():
        if value is None:
            _miss(missing, f"totals.{key}", "Garmin gave no value")
    used: Dict[str, Any] = {}
    thresholds = thresholds_block(sport, inputs.get("thresholds") or {}, missing)
    ftp = sc.num(sc.dig(thresholds, "ftp_w", "value"))
    detail: List[Dict[str, Any]] = []
    workout: Dict[str, Any] = {"linked": False, "match": None}
    if not isinstance(laps, list):
        _miss(missing, "laps", inputs.get("laps_why") or "Garmin gave no laps for this activity")
        out["sets"] = []
    elif sport == "swim" and facts["pool"]:
        block, rows = swim_block(laps, inputs.get("pool_m"), missing)
        used.update({k: RULES[k] for k in _RULES_SWIM})
        out["sets"] = swim_set_rows(laps, rows)
        out["swim"] = block
        if block["fins_suspected"]:
            flags.append("fins_suspected")
        if block["length_error_suspected"]:
            flags.append("length_errors_suspected")
        if block["kick_suspected"]:
            flags.append("kick_lengths_suspected")
        has_hr = any(lap.get("hr") for lap in laps)
        if has_hr and inputs.get("hr_strap") is not True:
            flags.append("wrist_hr_in_water_low_confidence")
            out["activity"]["hr_source"] = "wrist" if inputs.get("hr_strap") is False else "wrist_assumed"
        detail = [
            {
                "lap": r["lap"],
                "cls": r["cls"],
                "s": _r(r.get("seconds"), 1),
                "strokes": _r(r.get("strokes")),
                "stroke": r.get("stroke"),
                **({"note": "length_error_suspected"} if r["error"] else {}),
                **({"note": "kick_suspected"} if r["kick"] else {}),
            }
            for r in rows
        ]
        if inputs.get("workout") is not None:
            workout = {"linked": True, "match": None}
            _miss(missing, "workout.steps", "a swim's sets are read from its laps and lengths, not matched to steps")
    else:
        if sport == "swim":
            _miss(missing, "swim.lengths", "an open-water swim has no pool lengths")
        steps, how = match_steps(laps, inputs.get("workout"), inputs.get("fit_steps"))
        linked = how is not None
        if inputs.get("workout") is not None or inputs.get("fit_steps"):
            workout = {"linked": linked, "match": how}
            if not linked:
                _miss(missing, "workout.match", "the laps do not meet the planned workout's steps")
        elif inputs.get("workout_why"):
            _miss(missing, "workout", str(inputs["workout_why"]))
        reps, sets = intervals(laps, steps, sport, ftp, linked, missing)
        used.update({k: RULES[k] for k in _RULES_INTERVALS})
        if how == "lap_order":
            used.update({k: RULES[k] for k in _RULES_STEP_ORDER})
        out["sets"] = sets
        out["reps"] = {
            "count": len(reps),
            "in_sets": sum(1 for r in reps if r["set"] is not None),
            "bands": {b: sum(1 for r in reps if r["band"] == b) for b in ("in_range", "near", "off")}
            if linked
            else None,
        }
        detail = [_clean_rep(r) for r in reps]
    out["workout"] = workout
    shown = int(RULES["concise_sets_max"])
    if len(out["sets"]) > shown and response_format == "concise":
        out["sets_not_shown"] = len(out["sets"]) - shown
        out["sets"] = out["sets"][:shown]
    if response_format == "detailed":
        cap = int(RULES["detailed_rows_max"])
        out["lengths" if sport == "swim" and facts["pool"] else "rep_list"] = detail[:cap]
        if len(detail) > cap:
            out["rows_not_shown"] = len(detail) - cap
    out["thresholds"] = thresholds
    if facts["date"]:
        out["context"] = context_block(
            facts["date"], inputs.get("context") or {}, missing, bool(inputs.get("key_mode"))
        )
    else:
        _miss(missing, "context", "Garmin gave no start date for the activity")
    out["flags"] = flags
    out["thresholds_used"] = used
    out["missing"] = missing
    return out


# --- Garmin calls -----------------------------------------------------------------------------------------------


def _why(result: Optional[Mapping[str, Any]], default: str) -> str:
    if isinstance(result, Mapping) and not result.get("ok") and result.get("error"):
        return str(result["error"])
    return default


def _link_entry(
    entries: Sequence[Mapping[str, Any]], activity_id: int, sport: str
) -> Tuple[Optional[Mapping[str, Any]], Optional[str]]:
    for e in entries:
        if sc.path_int_id(e.get("associatedActivityId")) == activity_id:
            return e, None
    same = [e for e in entries if sc.sport_group(e.get("workoutType")) == sport and not e.get("associatedActivityId")]
    if len(same) == 1:
        return same[0], None
    if len(same) > 1:
        return None, "several planned workouts of this sport that day; none is linked to the activity"
    return None, "no planned workout of this sport on the Garmin calendar that day"


def _curate(raw: Any) -> Optional[Dict[str, Any]]:
    curate = ds._upstream("workouts", "_curate_workout_details")
    if curate is None or not isinstance(raw, dict) or not raw:
        return None
    try:
        out = curate(raw)
    except Exception:  # noqa: BLE001 - an unreadable workout is no workout
        return None
    return out if isinstance(out, dict) else None


def _calls(client: Any, number: int, facts: Mapping[str, Any], key_mode: bool) -> Dict[str, sc.Call]:
    """The second round: the laps, the calendar of the day, the sport's threshold and the context."""
    day, sport = facts["date"], facts["sport"]
    calls: Dict[str, sc.Call] = {
        "laps": sc.call(sc.client_method(client, "download_activity" if key_mode else "get_activity_splits"), number)
    }
    if day:
        prev = (dt.date.fromisoformat(day) - dt.timedelta(days=1)).isoformat()
        search = sc.activities_call(client)
        calls["sleep"] = sc.call(sc.client_method(client, "get_sleep_data"), day)
        calls["previous"] = sc.call(search, params={"startDate": prev, "endDate": prev, "start": "0", "limit": "50"})
        if not key_mode:
            calls["readiness"] = sc.call(sc.client_method(client, "get_training_readiness"), day)
            calls["schedule"] = sc.call(sc.client_method(client, "query_garmin_graphql"), ds.schedule_query(day, day))
        if sport == "swim" and facts["pool"]:
            first_day = (dt.date.fromisoformat(day) - dt.timedelta(days=7 * SWIM_HISTORY_WEEKS)).isoformat()
            params = {"startDate": first_day, "endDate": day, "start": "0", "limit": "200", "activityType": "swimming"}
            calls["swims"] = sc.call(search, params=params)
    if not key_mode and sport == "bike":
        calls["ftp"] = sc.call(sc.client_method(client, "get_cycling_ftp"))
    if not key_mode and sport == "run":
        calls["lactate"] = sc.call(sc.client_method(client, "get_lactate_threshold"))
    return calls


def _lap_inputs(inputs: Dict[str, Any], results: Mapping[str, Dict[str, Any]], key_mode: bool) -> None:
    raw_laps = sc.data_of(results.get("laps"))
    if not key_mode:
        inputs["laps"] = laps_from_splits(raw_laps)
        inputs["laps_why"] = _why(results.get("laps"), "Garmin gave no laps for this activity")
        inputs["hr_strap"] = None
        return
    import analyze_fit

    parsed: Optional[Dict[str, Any]] = None
    try:
        parsed = analyze_fit.parse(raw_laps) if raw_laps is not None else None
    except analyze_fit.FitUnreadable as exc:
        inputs["laps_why"] = f"the activity file could not be read: {exc}"
    if parsed is not None:
        inputs["laps"] = parsed["laps"]
        inputs["fit_steps"] = parsed["steps"] or None
        inputs["pool_m"] = parsed["pool_length_m"]
        inputs["hr_strap"] = parsed["hr_strap"]
    else:
        inputs.setdefault("laps_why", _why(results.get("laps"), "Garmin gave no activity file"))
    if not inputs.get("fit_steps"):
        inputs["workout_why"] = "the activity file holds no workout steps, and the calendar is " + sc.NOT_WITH_KEY


async def _workout_inputs(
    inputs: Dict[str, Any],
    client: Any,
    results: Mapping[str, Dict[str, Any]],
    number: int,
    sport: str,
    remaining: float,
) -> None:
    """The linked planned workout (curated), or workout_why."""
    entries = ds.schedule_entries(sc.data_of(results.get("schedule")))
    if entries is None:
        inputs["workout_why"] = _why(results.get("schedule"), "the Garmin calendar could not be read")
        return
    entry, why = _link_entry(entries, number, sport)
    spec = ds._workout_call(client, dict(entry)) if entry is not None else None
    if spec is None:
        inputs["workout_why"] = why or "the planned workout has no id to read"
        return
    detail = await sc.fetch_all({"workout": spec}, timeout_s=CALL_TIMEOUT_S, deadline_s=remaining)
    curated = _curate(sc.data_of(detail.get("workout")))
    if curated is None:
        inputs["workout_why"] = _why(detail.get("workout"), "the planned workout's steps could not be read")
    inputs["workout"] = curated


async def build_analysis(
    client: Any,
    activity_id: Any,
    response_format: str = "concise",
    *,
    key_mode: bool = False,
) -> Dict[str, Any]:
    """The analysis dict. BadArgument for a bad argument, SystemicFailure when the first call fails for every call
    alike, NoData when Garmin has no such activity."""
    started = time.monotonic()
    number = sc.path_int_id(activity_id if not isinstance(activity_id, str) else activity_id.strip())
    if number is None:
        raise _bad("activity_id must be a Garmin activity id (digits)")
    fmt = str(response_format or "concise").strip().lower()
    if fmt not in FORMATS:
        raise _bad("response_format must be concise or detailed")
    first = await sc.fetch_all(
        {"activity": sc.call(sc.client_method(client, "get_activity"), number)},
        first="activity",
        timeout_s=CALL_TIMEOUT_S,
        deadline_s=DEADLINE_S,
    )
    failed = sc.systemic_failure(first, "activity")
    if failed:
        raise sc.SystemicFailure(failed)
    activity = sc.data_of(first.get("activity"))
    if not isinstance(activity, dict) or not activity:
        raise sc.NoData(f"Garmin has no activity {number}")
    facts = activity_facts(activity)
    day, sport = facts["date"], facts["sport"]
    remaining = max(0.0, DEADLINE_S - (time.monotonic() - started))
    results = await sc.fetch_all(
        _calls(client, number, facts, key_mode), timeout_s=CALL_TIMEOUT_S, deadline_s=remaining
    )
    inputs: Dict[str, Any] = {
        "activity": activity,
        "activity_id": number,
        "key_mode": key_mode,
        "source": "fit" if key_mode else "splits",
        "missing": [],
    }
    _lap_inputs(inputs, results, key_mode)
    inputs["thresholds"] = {
        "ftp": sc.data_of(results.get("ftp")),
        "ftp_why": sc.NOT_WITH_KEY if key_mode else _why(results.get("ftp"), "Garmin gave no cycling FTP"),
        "lactate": sc.data_of(results.get("lactate")),
        "lactate_why": sc.NOT_WITH_KEY
        if key_mode
        else _why(results.get("lactate"), "Garmin gave no lactate threshold"),
        "swim_why": _why(results.get("swims"), "the swim list could not be read"),
        "swim_date": day,
    }
    swims = sc.data_of(results.get("swims"))
    if day and isinstance(swims, list):
        inputs["thresholds"]["swim_estimate"] = swim_estimate(swims, dt.date.fromisoformat(day))
    inputs["context"] = {
        "sleep": sc.data_of(results.get("sleep")),
        "sleep_why": _why(results.get("sleep"), "Garmin has no synced sleep for that night"),
        "readiness": sc.data_of(results.get("readiness")),
        "readiness_why": _why(results.get("readiness"), "Garmin has no readiness for that morning"),
        "previous": sc.data_of(results.get("previous")),
        "previous_why": _why(results.get("previous"), "the day before's activities could not be read"),
    }
    if not key_mode and day:
        remaining = max(0.0, DEADLINE_S - (time.monotonic() - started))
        await _workout_inputs(inputs, client, results, number, sport, remaining)
    return analysis_from(inputs, fmt)


def approx_tokens(text: str) -> int:
    return int(math.ceil(len(text) / CHARS_PER_TOKEN))


# --- MCP tool -----------------------------------------------------------------------------------------------------


def register_tools(app: Any, get_client: Callable[[], Any], key_mode: bool = False) -> Any:
    """Register analyze_activity on upstream's (filtered) app. Key mode reads the activity's FIT file instead
    of Garmin's splits."""

    @app.tool()
    @mcp2_compat.server_loop
    async def analyze_activity(activity_id: str, response_format: str = "concise") -> str:
        """One activity's intervals, sets and swim lengths, computed on the server: use it for "how was my
        swim/ride/run?" or "did I hit my intervals?" instead of reading splits.

        Reps against the planned workout's own targets (% of target, in range / near / off), sets (mean,
        spread, fade, HR drift); for a pool swim, lengths classed normal, drill, rest or fins_suspected, with
        times, strokes and SWOLF per 25 m. Also the threshold used, last night's sleep, readiness and the day
        before's load. Explain its numbers; do not recompute them. A value in "missing" is missing: say so.

        Args:
            activity_id: Garmin activity id (from get_activities or get_activities_by_date).
            response_format: concise (sets and totals) or detailed (adds every rep or length).
        """
        try:
            result = await build_analysis(get_client(), activity_id, response_format, key_mode=key_mode)
        except (sc.BadArgument, sc.SystemicFailure) as exc:
            return f"Error: {exc}"
        return sc.compact_json(result)

    return app
