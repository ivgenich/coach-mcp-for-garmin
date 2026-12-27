"""Stored activity analyses (1.4.0, ANALYSIS_STORE=on): the per-session trend numbers and the trend arithmetic.

Pure and standard library only (the swim and set numbers come from analyze_activity, imported when needed). Two parts:

- session_metrics(extract): the numbers get_metric_trend reads, computed once from an activity's compact numeric
  extract (analysis_store.check_extract) when the analysis is stored, and again when METRICS_VERSION or the
  analysis rules change. {"values": {key: number}, "why": {key: reason}}: a key is a metric, or "metric:filter"
  (a swim stroke, a best effort). A metric that does not apply or cannot be computed has a reason, never a value.
- trend(points) and build_trend(rows, ...): the series, n, the least-squares slope per week, the change over the
  range (in the metric's unit, and as a % except for decoupling) and which way is better, from stored rows of one
  rules version only; every row left out is listed with its reason. A series of fewer than TREND_MIN_SESSIONS
  sessions or TREND_MIN_DAYS days keeps its numbers and is marked too_little_data.

The definitions (docs/tools.md#get_metric_trend says the same):

- swim_strokes_per_25m, swim_seconds_per_25m: analyze_activity's own numbers (analyze_activity.normal_stats,
  through trend_numbers: one source of truth): the median strokes (seconds) per 25 m of the session's normal
  lengths, the classes analyze_activity gives them (no fins, drill, kick, rest or length-error lengths; the
  athlete's declared classes when the analysis had a log_feedback record). The filter names a stroke (freestyle,
  backstroke, breaststroke, butterfly): the same medians over that stroke's normal lengths.
- ef (efficiency factor, Coggan and Friel): bike normalized power (W) / average heart rate; run average speed
  (m/min) / average heart rate. Steady sessions only: at least STEADY_MIN_S long, no rest or recovery laps, no
  interval laps of more than one planned step (a workout of one work step, its laps all that step, is steady;
  interval laps with no step are steady only when they make up all the work in one run, with no other work lap
  among them), no set whose reps have other laps between them (an interval session without a linked workout,
  such as a Zwift workout with a lap per block), and weekly_status.effort_steady true (indoors, or outdoors under
  its variability and climbing limits; an ascent of 0 m is a number).
- decoupling (aerobic decoupling, Friel, "The Cyclist's Training Bible" and TrainingPeaks' Pw:Hr / Pa:Hr),
  lap-based (analyze_activity computes no decoupling; get_weekly_status' comes from per-second data): the
  session's timer time split in two equal halves (a lap across the middle split pro rata); EF of each half
  (time-weighted lap power, or speed, over time-weighted lap heart rate); decoupling % = (EF second half - EF
  first half) / EF first half x 100. The sign is get_weekly_status's: negative = heart rate rose relative to
  output (Friel writes the same number with the opposite sign). Long sessions only: at least LONG_MIN_S (the
  weekly status' long_session_min).
- interval_compliance: analyze_activity's sets (through trend_numbers): each set's % of target as the answer
  gives it (the set's mean / the middle of its target range x 100, whole), averaged over the session's sets with
  a target, weighted by their reps. Runs and rides with a linked planned workout (a swim's sets have no target).
- best_effort: lap-based, never from per-second samples: the best average over whole consecutive laps, in their
  real order with the rest and recovery laps in them, that together last at least the effort's time (power, W,
  higher is better) or cover at least its distance (the time for that distance at that average speed, s, lower
  is better); every such window is tried. Swims: analyze_activity.best_normal_s, the
  fastest consecutive normal lengths within one lap (so 100 m is the answer's best_s["100"]); a swim without a
  normal length has no_normal_lengths.

Which way is better (BETTER, the answer's "better"): fewer seconds and fewer strokes per 25 m, a higher EF, a
higher best power and a lower best time ("lower" / "higher"); decoupling "closer_to_0" (either sign is a change
between the halves); interval_compliance "closer_to_100" (100 is the middle of the targets; above it is not
better). Decoupling is a % near 0, so a % of its start value means nothing: its change_pct is always null and
"change" (percentage points) is the number to give.

Training data only: wellness numbers, not medical advice.
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

# 2: an interval set with recoveries is not steady; swim best efforts from normal lengths.
# 3 (1.4.1): best efforts over the laps in their real order, recoveries in (never reps joined across them), the
# best of every window; interval laps with no planned step that make up all the work are one block (the worker's
# rows of a steady workout get an EF). Raised so the daily sweep re-derives every stored row from its extract
# (analysis_rederive, no Garmin call).
METRICS_VERSION = 3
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
    "interval_compliance": ("run", "bike"),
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
R_SCALED = "targets_scaled"  # a ride whose targets were set for another FTP (reps.scaled_share)
R_FEW_LAPS = "too_few_laps"
R_NOT_COVERED = "effort_not_covered"
R_OLDER_RULES = "older_rules_not_rederived_yet"
R_NOT_COMPUTED = "not_computed"  # a stored row with neither a value nor a known reason for this key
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
        R_SCALED,
        R_FEW_LAPS,
        R_NOT_COVERED,
        R_OLDER_RULES,
        R_NOT_COMPUTED,
    }
)
# Which way is better, per metric (best_effort: per effort kind). The module docstring says why.
BETTER = {
    "swim_strokes_per_25m": "lower",
    "swim_seconds_per_25m": "lower",
    "ef": "higher",
    "decoupling": "closer_to_0",
    "interval_compliance": "closer_to_100",
}
EFFORT_BETTER = {"power": "higher", "distance": "lower"}
NO_CHANGE_PCT = frozenset({"decoupling"})
# Below either, the line's numbers are given but marked "too_little_data": any two points lie exactly on a line, and
# over less than a week slope_per_week is a guess at days nobody measured.
TREND_MIN_SESSIONS = 3
TREND_MIN_DAYS = 7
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


def _swim(numbers: Mapping[str, Any], values: Dict[str, float], why: Dict[str, str]) -> None:
    swim = numbers.get("swim") or {}
    for filt in ("",) + STROKES:
        stats = swim.get(filt) or {}
        for name, field in (
            ("swim_seconds_per_25m", "median_s_per_25m"),
            ("swim_strokes_per_25m", "median_strokes_per_25m"),
        ):
            key = metric_key(name, filt)
            value = _num(stats.get(field))
            if value is None:
                why[key] = R_NO_LENGTHS
            else:
                values[key] = value


def _laps(extract: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    return [lap for lap in extract.get("laps") or [] if _pos(lap.get("s"))]


def _output(sport: str, lap: Mapping[str, Any]) -> Optional[float]:
    if sport == "bike":
        return _pos(lap.get("p"))
    v = _pos(lap.get("v"))
    if v is None and _pos(lap.get("m")) and _pos(lap.get("s")):
        v = float(lap["m"]) / float(lap["s"])
    return v * 60.0 if v is not None else None  # m/min


def _breaks(laps: Sequence[Mapping[str, Any]]) -> bool:
    """True when the laps hold a rest or recovery lap, or interval laps that are not one block: laps of more than
    one planned step, or, with no planned step at all, interval laps mixed with other work laps or cut by an easy
    lap. Interval laps with no step that make up all the work in one run are one block: the history worker reads
    no calendar, so its laps of a one-step workout have no step, and Garmin marks every lap of a plain run
    INTERVAL (C16). An interval session of that shape is still caught by its sets (interval_sets)."""
    if any(lap.get("kind") in BREAK_KINDS - {"interval"} for lap in laps):
        return True
    steps = {lap.get("step") for lap in laps if lap.get("kind") == "interval"}
    if steps == {None}:
        work = [i for i, lap in enumerate(laps) if lap.get("kind") not in ("warmup", "cooldown")]
        mixed = any(laps[i].get("kind") != "interval" for i in work)
        return mixed or work != list(range(work[0], work[-1] + 1))
    return bool(steps) and (len(steps) > 1 or None in steps)


def _steady(extract: Mapping[str, Any], sport: str, numbers: Mapping[str, Any]) -> Optional[str]:
    """None when the session is steady, else the reason it is not (or cannot be told)."""
    seconds = _pos(extract.get("seconds"))
    if seconds is None or seconds < STEADY_MIN_S:
        return R_SHORT
    if _breaks(extract.get("laps") or []) or numbers.get("interval_sets"):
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


def _ef(
    extract: Mapping[str, Any], sport: str, numbers: Mapping[str, Any], values: Dict[str, float], why: Dict[str, str]
) -> None:
    reason = _steady(extract, sport, numbers)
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


def _compliance(numbers: Mapping[str, Any], values: Dict[str, float], why: Dict[str, str]) -> None:
    sets = [(r, p) for r, p in numbers.get("sets") or [] if r > 0]
    reps = sum(r for r, _p in sets)
    if reps <= 0:
        why["interval_compliance"] = R_SCALED if numbers.get("scaled") else R_NO_TARGETS
        return
    values["interval_compliance"] = round(sum(r * p for r, p in sets) / reps, 1)


def best_effort(laps: Sequence[Tuple[float, float, Optional[float]]], kind: str, size: float) -> Optional[float]:
    """The lap-based best effort over `laps` [(seconds, metres, watts)] in their real order (rest and recovery laps
    included, so reps are never joined across a recovery): the highest time-weighted power of whole consecutive
    laps lasting at least `size` s ("power"; a lap without power ends the window), or the lowest time for `size` m
    at the average speed of whole consecutive laps covering at least `size` m ("distance"). Every window long
    enough is tried, not only the shortest from each lap. None when no run of laps covers it."""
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
            elif metres >= size:
                value = size * secs / metres
                best = value if best is None else min(best, value)
    return best


def _best(
    extract: Mapping[str, Any], sport: str, numbers: Mapping[str, Any], values: Dict[str, float], why: Dict[str, str]
) -> None:
    if sport == "swim":  # analyze_activity's normal lengths, so the trend and best_s agree (module docstring)
        has_normal = _num(((numbers.get("swim") or {}).get("") or {}).get("median_s_per_25m")) is not None
        best = numbers.get("swim_best") or {}
        for name, (_kind, size) in EFFORTS["swim"].items():
            key = metric_key("best_effort", name)
            value = _num(best.get(str(int(size))))
            if value is not None:
                values[key] = round(value, 1)
            else:
                why[key] = R_NOT_COVERED if has_normal else R_NO_LENGTHS
        return
    # Every lap in its order: a recovery lap stays in the window (C15: dropping it joined the reps around it).
    rows = [(float(lap["s"]), _pos(lap.get("m")) or 0.0, _pos(lap.get("p"))) for lap in _laps(extract)]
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
    numbers: Dict[str, Any] = {}
    if sport in SPORTS:
        import analyze_activity  # its rules: the trend and the answer give the same number (module docstring)

        numbers = analyze_activity.trend_numbers(extract)
    if sport == "swim":
        _swim(numbers, values, why)
    if sport in ("run", "bike"):
        _ef(extract, sport, numbers, values, why)
        _decoupling(extract, sport, values, why)
        _compliance(numbers, values, why)
    if sport in SPORTS:
        _best(extract, sport, numbers, values, why)
    return {"values": values, "why": why}


# --- the trend ----------------------------------------------------------------------------------------------


def trend(points: Sequence[Tuple[dt.date, float]]) -> Dict[str, Optional[float]]:
    """{"slope_per_week", "change", "change_pct"} of the least-squares line through `points` (x: days since the
    first date). change = line at the last date - line at the first date; change_pct = 100 x change / |line at the
    first date|. None with fewer than 2 points or every point on one date; change_pct also None with the line at
    0 on the first date."""
    none: Dict[str, Optional[float]] = {"slope_per_week": None, "change": None, "change_pct": None}
    if len(points) < 2:
        return none
    first = min(d for d, _v in points)
    xs = [float((d - first).days) for d, _v in points]
    ys = [float(v) for _d, v in points]
    n = float(len(points))
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return none
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    start = my - slope * mx
    end = start + slope * max(xs)
    pct = None if start == 0 else round((end - start) / abs(start) * 100.0, 1)
    return {"slope_per_week": round(slope * 7.0, 4), "change": round(end - start, 4), "change_pct": pct}


def too_little_data(days: Sequence[dt.date]) -> Optional[Dict[str, Any]]:
    """The mark of a series too small to call a trend, else None: fewer than TREND_MIN_SESSIONS sessions, or fewer than
    TREND_MIN_DAYS days from the first to the last. It changes no number. None for an empty series: n is 0."""
    span = (max(days) - min(days)).days if days else 0
    if not days or (len(days) >= TREND_MIN_SESSIONS and span >= TREND_MIN_DAYS):
        return None
    return {
        "sessions": len(days),
        "span_days": span,
        "min_sessions": TREND_MIN_SESSIONS,
        "min_span_days": TREND_MIN_DAYS,
        "note_en": (
            f"Too little data to call it a trend: it takes {TREND_MIN_SESSIONS} sessions or more, the first and the last "
            f"{TREND_MIN_DAYS} days or more apart."
        ),
    }


def unit(metric: str, sport: str, filt: str) -> str:
    if metric == "ef":
        return EF_UNITS[sport]
    if metric == "best_effort":
        return EFFORT_UNITS[EFFORTS[sport][filt][0]]
    return UNITS[metric]


def better(metric: str, sport: str, filt: str) -> str:
    if metric == "best_effort":
        return EFFORT_BETTER[EFFORTS[sport][filt][0]]
    return BETTER[metric]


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
    read; any other row, and any row without a value, goes to `missing` with its reason (R_NOT_COMPUTED when the
    row gives none this module knows)."""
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
            missing.append({**ref, "reason": reason if reason in REASONS else R_NOT_COMPUTED})
            continue
        series.append({**ref, "value": value})
    points = [(dt.date.fromisoformat(p["date"]), p["value"]) for p in series]
    line = trend(points)
    little = too_little_data([day for day, _value in points])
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
        "change": line["change"],
        "change_pct": None if metric in NO_CHANGE_PCT else line["change_pct"],
        **({"too_little_data": little} if little else {}),
        "better": better(metric, sport, filt),
        "series": series,
        "missing": missing[:MISSING_MAX],
    }
    if len(missing) > MISSING_MAX:
        out["missing_more"] = len(missing) - MISSING_MAX
    return out
