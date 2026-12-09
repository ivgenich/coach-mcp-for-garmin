"""Stored activity analyses (1.4.0, ANALYSIS_STORE=on): the per-session trend numbers and the trend arithmetic.

Pure and standard library only. Two parts:

- session_metrics(extract): the numbers get_metric_trend reads, computed once from an activity's compact numeric
  extract (analysis_store.check_extract) when the analysis is stored, and again when METRICS_VERSION or the
  analysis rules change. {"values": {key: number}, "why": {key: reason}}: a key is a metric, or "metric:filter"
  (a swim stroke, a best effort). A metric that does not apply or cannot be computed has a reason, never a value.
- trend(points) and build_trend(rows, ...): the series, n, the least-squares slope per week and the % change
  over the range, from stored rows of one rules version only; every row left out is listed with its reason.

The definitions (docs/tools.md#get_metric_trend says the same):

- swim_strokes_per_25m, swim_seconds_per_25m: over the session's normal lengths only (the length class
  analyze_activity gave each length: "normal", not drill, kick, rest, short or long), sum of strokes (seconds)
  x 25 / sum of metres. The filter names a stroke (freestyle, backstroke, breaststroke, butterfly).
- ef (efficiency factor, Coggan and Friel): bike normalized power (W) / average heart rate; run average speed
  (m/min) / average heart rate. Steady sessions only: at least STEADY_MIN_S long, no interval, rest or recovery
  laps, and weekly_status.effort_steady true (indoors, or outdoors under its variability and climbing limits).
- decoupling (aerobic decoupling, Friel, "The Cyclist's Training Bible" and TrainingPeaks' Pw:Hr / Pa:Hr): the
  session's timer time split in two equal halves (a lap across the middle split pro rata); EF of each half
  (time-weighted lap power, or speed, over time-weighted lap heart rate); decoupling % = (EF second half - EF
  first half) / EF first half x 100. The sign is get_weekly_status's: negative = heart rate rose relative to
  output (Friel writes the same number with the opposite sign). Long sessions only: at least LONG_MIN_S (the
  weekly status' long_session_min).
- interval_compliance: % of target per session: over the work laps that carry a target range (power, speed or
  heart rate), the time-weighted mean of 100 x the lap's average / the middle of its target range.
- best_effort: lap-based, never from per-second samples: the best average over whole consecutive laps that
  together last at least the effort's time (power, W, higher is better) or cover at least its distance (the
  time for that distance at that average speed, s, lower is better).

Training data only: wellness numbers, not medical advice.
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

METRICS_VERSION = 1
SPORTS = ("run", "bike", "swim")
METRICS = (
    "swim_strokes_per_25m",
    "swim_seconds_per_25m",
    "ef",
    "decoupling",
    "interval_compliance",
    "best_effort",
)
METRIC_SPORTS: Dict[str, Tuple[str, ...]] = {
    "swim_strokes_per_25m": ("swim",),
    "swim_seconds_per_25m": ("swim",),
    "ef": ("run", "bike"),
    "decoupling": ("run", "bike"),
    "interval_compliance": SPORTS,
    "best_effort": SPORTS,
}
STROKES = ("freestyle", "backstroke", "breaststroke", "butterfly")
# effort -> (kind, size): "power" over at least `size` seconds, "distance" over at least `size` metres.
EFFORTS: Dict[str, Dict[str, Tuple[str, float]]] = {
    "bike": {"power_1min": ("power", 60.0), "power_5min": ("power", 300.0), "power_20min": ("power", 1200.0)},
    "run": {"pace_1km": ("distance", 1000.0), "pace_5km": ("distance", 5000.0), "pace_10km": ("distance", 10000.0)},
    "swim": {"pace_100m": ("distance", 100.0), "pace_400m": ("distance", 400.0)},
}
UNITS = {
    "swim_strokes_per_25m": "strokes per 25 m",
    "swim_seconds_per_25m": "s per 25 m",
    "decoupling": "%",
    "interval_compliance": "% of target",
}
EF_UNITS = {"bike": "W per bpm", "run": "m/min per bpm"}
EFFORT_UNITS = {"power": "W", "distance": "s"}
STEADY_MIN_S = 20 * 60
LONG_MIN_S = 60 * 60  # weekly_status.THRESHOLDS["long_session_min"]
WORK_KINDS = frozenset({"interval", "active"})
BREAK_KINDS = frozenset({"interval", "rest", "recovery"})
TARGET_TYPES = ("power", "speed", "hr")

# Reasons a session has no value for a metric (fixed words; get_metric_trend lists them in `missing`).
R_SPORT = "other_sport"
R_NO_LENGTHS = "no_normal_lengths"
R_NOT_STEADY = "not_steady"
R_STEADY_UNKNOWN = "steadiness_unknown"
R_SHORT = "too_short"
R_NOT_LONG = "not_long"
R_NO_HR = "no_heart_rate"
R_NO_OUTPUT = "no_power_or_speed"
R_NO_TARGETS = "no_targets"
R_FEW_LAPS = "too_few_laps"
R_NOT_COVERED = "effort_not_covered"
R_OLDER_RULES = "older_rules_not_rederived_yet"
REASONS = frozenset(
    {
        R_SPORT,
        R_NO_LENGTHS,
        R_NOT_STEADY,
        R_STEADY_UNKNOWN,
        R_SHORT,
        R_NOT_LONG,
        R_NO_HR,
        R_NO_OUTPUT,
        R_NO_TARGETS,
        R_FEW_LAPS,
        R_NOT_COVERED,
        R_OLDER_RULES,
    }
)
MISSING_MAX = 60


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    v = float(value)
    return v if math.isfinite(v) else None


def _pos(value: Any) -> Optional[float]:
    v = _num(value)
    return v if v is not None and v > 0 else None


def metric_key(metric: str, filt: str = "") -> str:
    return f"{metric}:{filt}" if filt else metric


# --- per session --------------------------------------------------------------------------------------------


def _swim(extract: Mapping[str, Any], values: Dict[str, float], why: Dict[str, str]) -> None:
    lengths = [x for x in extract.get("lengths") or [] if x.get("cls") == "normal"]
    for filt in ("",) + STROKES:
        mine = [x for x in lengths if not filt or x.get("stroke") == filt]
        timed = [x for x in mine if _pos(x.get("m")) and _pos(x.get("s"))]
        stroked = [x for x in timed if _num(x.get("n")) is not None]
        for name, rows, field in (
            ("swim_seconds_per_25m", timed, "s"),
            ("swim_strokes_per_25m", stroked, "n"),
        ):
            key = metric_key(name, filt)
            m = sum(float(x["m"]) for x in rows)
            if not rows or m <= 0:
                why[key] = R_NO_LENGTHS
                continue
            values[key] = round(sum(float(x[field]) for x in rows) * 25.0 / m, 2)


def _laps(extract: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    return [lap for lap in extract.get("laps") or [] if _pos(lap.get("s"))]


def _output(sport: str, lap: Mapping[str, Any]) -> Optional[float]:
    if sport == "bike":
        return _pos(lap.get("p"))
    v = _pos(lap.get("v"))
    if v is None and _pos(lap.get("m")) and _pos(lap.get("s")):
        v = float(lap["m"]) / float(lap["s"])
    return v * 60.0 if v is not None else None  # m/min


def _steady(extract: Mapping[str, Any], sport: str) -> Optional[str]:
    """None when the session is steady, else the reason it is not (or cannot be told)."""
    seconds = _pos(extract.get("seconds"))
    if seconds is None or seconds < STEADY_MIN_S:
        return R_SHORT
    if any(lap.get("kind") in BREAK_KINDS for lap in extract.get("laps") or []):
        return R_NOT_STEADY
    import weekly_status  # its steadiness rule, so the weekly decoupling and this agree

    steady = weekly_status.effort_steady(
        sport,
        extract.get("type"),
        sub_sport=extract.get("sub_sport"),
        avg_power=extract.get("avg_power"),
        normalized_power=extract.get("np"),
        ascent_m=extract.get("ascent_m"),
        seconds=seconds,
    )
    if steady is None:
        return R_STEADY_UNKNOWN
    return None if steady else R_NOT_STEADY


def _ef(extract: Mapping[str, Any], sport: str, values: Dict[str, float], why: Dict[str, str]) -> None:
    reason = _steady(extract, sport)
    hr = _pos(extract.get("avg_hr"))
    if reason is None and hr is None:
        reason = R_NO_HR
    if reason is None:
        if sport == "bike":
            out = _pos(extract.get("np"))
        else:
            meters, seconds = _pos(extract.get("meters")), _pos(extract.get("seconds"))
            out = meters / seconds * 60.0 if meters and seconds else None
        if out is None:
            reason = R_NO_OUTPUT
        else:
            values["ef"] = round(out / float(hr or 1.0), 3)
            return
    why["ef"] = reason


def halves(laps: Sequence[Tuple[float, float, float]]) -> Optional[Tuple[float, float]]:
    """EF of the first and the second half of `laps` [(seconds, output, hr)], each half time-weighted, a lap
    across the middle split pro rata. None when a half has no time."""
    total = sum(s for s, _o, _h in laps)
    if total <= 0:
        return None
    mid = total / 2.0
    acc = [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]  # seconds, output x seconds, hr x seconds
    t = 0.0
    for s, o, h in laps:
        first = max(0.0, min(s, mid - t))
        for half, part in ((0, first), (1, s - first)):
            if part > 0:
                acc[half][0] += part
                acc[half][1] += o * part
                acc[half][2] += h * part
        t += s
    if acc[0][0] <= 0 or acc[1][0] <= 0 or acc[0][2] <= 0 or acc[1][2] <= 0:
        return None
    return acc[0][1] / acc[0][2], acc[1][1] / acc[1][2]


def _decoupling(extract: Mapping[str, Any], sport: str, values: Dict[str, float], why: Dict[str, str]) -> None:
    seconds = _pos(extract.get("seconds"))
    if seconds is None or seconds < LONG_MIN_S:
        why["decoupling"] = R_NOT_LONG
        return
    rows: List[Tuple[float, float, float]] = []
    for lap in _laps(extract):
        out, hr = _output(sport, lap), _pos(lap.get("hr"))
        if hr is None:
            why["decoupling"] = R_NO_HR
            return
        if out is None:
            why["decoupling"] = R_NO_OUTPUT
            return
        rows.append((float(lap["s"]), out, hr))
    got = halves(rows) if len(rows) >= 2 else None
    if got is None or got[0] <= 0:
        why["decoupling"] = R_FEW_LAPS
        return
    values["decoupling"] = round((got[1] - got[0]) / got[0] * 100.0, 1)


def _achieved(lap: Mapping[str, Any]) -> Optional[float]:
    kind = lap.get("tt")
    if kind == "power":
        return _pos(lap.get("p"))
    if kind == "hr":
        return _pos(lap.get("hr"))
    if kind == "speed":
        v = _pos(lap.get("v"))
        if v is None and _pos(lap.get("m")) and _pos(lap.get("s")):
            v = float(lap["m"]) / float(lap["s"])
        return v
    return None


def _compliance(extract: Mapping[str, Any], values: Dict[str, float], why: Dict[str, str]) -> None:
    weighted, seconds = 0.0, 0.0
    for lap in _laps(extract):
        lo, hi = _pos(lap.get("lo")), _pos(lap.get("hi"))
        got = _achieved(lap)
        if lap.get("kind") not in WORK_KINDS or lo is None or hi is None or got is None:
            continue
        s = float(lap["s"])
        weighted += 100.0 * got / ((lo + hi) / 2.0) * s
        seconds += s
    if seconds <= 0:
        why["interval_compliance"] = R_NO_TARGETS
        return
    values["interval_compliance"] = round(weighted / seconds, 1)


def best_effort(laps: Sequence[Tuple[float, float, Optional[float]]], kind: str, size: float) -> Optional[float]:
    """The lap-based best effort over `laps` [(seconds, metres, watts)]: the highest time-weighted power of
    whole consecutive laps lasting at least `size` s ("power"), or the lowest time for `size` m at the average
    speed of whole consecutive laps covering at least `size` m ("distance"). None when no run of laps covers it."""
    best: Optional[float] = None
    for i in range(len(laps)):
        secs = metres = work = 0.0
        for j in range(i, len(laps)):
            s, m, p = laps[j]
            secs += s
            metres += m
            if kind == "power":
                if p is None:
                    break
                work += p * s
                if secs >= size:
                    value = work / secs
                    best = value if best is None else max(best, value)
                    break
            elif metres >= size:
                value = size * secs / metres
                best = value if best is None else min(best, value)
                break
    return best


def _best(extract: Mapping[str, Any], sport: str, values: Dict[str, float], why: Dict[str, str]) -> None:
    rows = [
        (float(lap["s"]), _pos(lap.get("m")) or 0.0, _pos(lap.get("p")))
        for lap in _laps(extract)
        if lap.get("kind") not in ("rest", "recovery")
    ]
    for name, (kind, size) in EFFORTS.get(sport, {}).items():
        key = metric_key("best_effort", name)
        value = best_effort(rows, kind, size)
        if value is None:
            why[key] = R_NOT_COVERED
        else:
            values[key] = round(value, 1)


def session_metrics(extract: Mapping[str, Any]) -> Dict[str, Any]:
    """{"values": {key: number}, "why": {key: reason}} of one checked extract (module docstring)."""
    values: Dict[str, float] = {}
    why: Dict[str, str] = {}
    sport = str(extract.get("sport") or "other")
    for metric, sports in METRIC_SPORTS.items():
        if sport not in sports:
            why[metric] = R_SPORT
    if sport == "swim":
        _swim(extract, values, why)
    if sport in ("run", "bike"):
        _ef(extract, sport, values, why)
        _decoupling(extract, sport, values, why)
    if sport in SPORTS:
        _compliance(extract, values, why)
        _best(extract, sport, values, why)
    return {"values": values, "why": why}


# --- the trend ----------------------------------------------------------------------------------------------


def trend(points: Sequence[Tuple[dt.date, float]]) -> Dict[str, Optional[float]]:
    """{"slope_per_week", "change_pct"} of the least-squares line through `points` (x: days since the first
    date). change_pct = 100 x (line at the last date - line at the first date) / line at the first date. None
    with fewer than 2 points, every point on one date, or the line at 0 on the first date."""
    if len(points) < 2:
        return {"slope_per_week": None, "change_pct": None}
    first = min(d for d, _v in points)
    xs = [float((d - first).days) for d, _v in points]
    ys = [float(v) for _d, v in points]
    n = float(len(points))
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return {"slope_per_week": None, "change_pct": None}
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    start = my - slope * mx
    end = start + slope * max(xs)
    change = None if start == 0 else round((end - start) / abs(start) * 100.0, 1)
    return {"slope_per_week": round(slope * 7.0, 4), "change_pct": change}


def unit(metric: str, sport: str, filt: str) -> str:
    if metric == "ef":
        return EF_UNITS[sport]
    if metric == "best_effort":
        return EFFORT_UNITS[EFFORTS[sport][filt][0]]
    return UNITS[metric]


def build_trend(
    rows: Iterable[Mapping[str, Any]],
    metric: str,
    sport: str,
    filt: str,
    start: dt.date,
    end: dt.date,
    rules_version: str,
    metrics_version: int = METRICS_VERSION,
) -> Dict[str, Any]:
    """The trend of `metric` (with `filt`) over stored rows [{activity_id, day, sport, rules_version,
    metrics_version, metrics}] of `sport` dated start..end. Only rows of rules_version and metrics_version are
    read; any other row, and any row without a value, goes to `missing` with its reason."""
    key = metric_key(metric, filt)
    series: List[Dict[str, Any]] = []
    missing: List[Dict[str, Any]] = []
    for row in sorted(rows, key=lambda r: (r["day"], r["activity_id"])):
        if row.get("sport") != sport or not start <= row["day"] <= end:
            continue
        ref = {"date": row["day"].isoformat(), "activity_id": row["activity_id"]}
        if row.get("rules_version") != rules_version or row.get("metrics_version") != metrics_version:
            missing.append({**ref, "reason": R_OLDER_RULES})
            continue
        metrics = row.get("metrics") or {}
        value = _num((metrics.get("values") or {}).get(key))
        if value is None:
            reason = (metrics.get("why") or {}).get(key) or (metrics.get("why") or {}).get(metric)
            missing.append({**ref, "reason": reason if reason in REASONS else R_NO_OUTPUT})
            continue
        series.append({**ref, "value": value})
    line = trend([(dt.date.fromisoformat(p["date"]), p["value"]) for p in series])
    out: Dict[str, Any] = {
        "metric": metric,
        "sport": sport,
        "filter": filt or None,
        "unit": unit(metric, sport, filt),
        "rules_version": rules_version,
        "date_range": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "first": series[0]["date"] if series else None,
            "last": series[-1]["date"] if series else None,
        },
        "n": len(series),
        "slope_per_week": line["slope_per_week"],
        "change_pct": line["change_pct"],
        "series": series,
        "missing": missing[:MISSING_MAX],
    }
    if len(missing) > MISSING_MAX:
        out["missing_more"] = len(missing) - MISSING_MAX
    return out
