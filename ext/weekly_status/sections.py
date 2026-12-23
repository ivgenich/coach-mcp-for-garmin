"""The report's sections (HRV, sleep, volume, load, fitness, plan, body, gear, the long session and its
decoupling), and the rules that read them: the flags and the level."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional, Tuple, cast

import garmin_lists as gl
import status_common as sc

from weekly_status.base import (
    ACWR_STATUS_EN,
    DETAILS_MIN_SAMPLES,
    ELEVATION_NOISE_M,
    HRV_STATUS_EN,
    INDOOR_MARKERS,
    PLAN_EARLY_DAYS,
    PLAN_LATE_DAYS,
    SPORTS,
    STEADY_MAX_ASCENT_M_PER_H,
    STEADY_MAX_VI,
    THRESHOLDS,
    TRAINING_BALANCE_EN,
    TRAINING_STATUS_EN,
    _ge,
    _label_map,
)


# --- sections -----------------------------------------------------------------


def hrv_section(weeks: List[Dict[str, Any]]) -> Dict[str, Any]:
    """weeks = parse_hrv() of end_date, -7, -14, -21 (HRV_WEEKS order)."""
    values = [w.get("weekly_avg") for w in weeks]
    avg_7d = sc.rnd(values[0]) if values else None
    present = [v for v in values if v is not None]
    avg_28d = sc.rnd(sum(present) / len(present)) if len(present) >= 2 else None
    first = weeks[0] if weeks else {}
    status = first.get("status")
    return {
        "avg_7d": avg_7d,
        "avg_28d": avg_28d,
        "delta_ms": avg_7d - avg_28d if avg_7d is not None and avg_28d is not None else None,
        "status": status,
        "status_en": _label_map(HRV_STATUS_EN, status),
        "balanced_low": sc.rnd(first.get("balanced_low")),
        "balanced_upper": sc.rnd(first.get("balanced_upper")),
        "weeks_in_avg_28d": len(present) if avg_28d is not None else 0,
    }


def sleep_section(nights: List[Optional[Dict[str, Any]]], sleep_h: Optional[float] = None) -> Dict[str, Any]:
    sleep_h = THRESHOLDS["sleep_h"] if sleep_h is None else sleep_h
    got = [n for n in nights if n]
    if not got:
        return {"avg_h": None, "avg_hhmm": None, "nights": 0, "nights_under_6h": None, "avg_score": None}
    hours = [n["hours"] for n in got]
    avg = sum(hours) / len(hours)
    scores = [n["score"] for n in got if n.get("score") is not None]
    return {
        "avg_h": round(avg, 2),
        "avg_hhmm": sc.hours_to_hmm(avg),
        "nights": len(got),
        "nights_under_6h": sum(1 for h in hours if sc.sleep_hours(h) < sleep_h),
        "avg_score": sc.rnd(sum(scores) / len(scores)) if scores else None,
    }


def odd_field(acts: List[Dict[str, Any]], name: str) -> bool:
    """True when an activity's "seconds" or "meters" was there but could not be read (parse_activities)."""
    return any(name in (a.get("odd") or ()) for a in acts)


def _total(acts: List[Dict[str, Any]], name: str) -> Optional[float]:
    """The sum of "seconds" or "meters", or None when one of them could not be read: a sum without it is wrong."""
    return None if odd_field(acts, name) else sum(a[name] for a in acts)


def _per(value: Optional[float], unit: float, digits: int) -> Optional[float]:
    return None if value is None else round(value / unit, digits)


def _hhmm(seconds: Optional[float]) -> Optional[str]:
    return None if seconds is None else sc.hours_to_hmm(seconds / 3600)


def volume_section(acts: Optional[List[Dict[str, Any]]], start: dt.date, end: dt.date) -> Dict[str, Any]:
    """Sessions, km and hours per sport group, this week and the 7 days before."""
    keys = ("sessions", "km", "hours", "hhmm", "prev_sessions", "prev_km", "prev_hours", "prev_hhmm")
    if acts is None:
        out: Dict[str, Any] = {g: dict.fromkeys(keys) for g in SPORTS}
        out.update(total_hours=None, total_hhmm=None, prev_total_hours=None, prev_total_hhmm=None, change_pct=None)
        return out
    prev_start = start - dt.timedelta(days=7)
    this_week = [a for a in acts if start <= a["date"] <= end]
    prev_week = [a for a in acts if prev_start <= a["date"] < start]
    out = {}
    for group in SPORTS:
        now = [a for a in this_week if a["sport"] == group]
        before = [a for a in prev_week if a["sport"] == group]
        seconds, pseconds = _total(now, "seconds"), _total(before, "seconds")
        out[group] = {
            "sessions": len(now),
            "km": _per(_total(now, "meters"), 1000, 1),
            "hours": _per(seconds, 3600, 2),
            "hhmm": _hhmm(seconds),
            "prev_sessions": len(before),
            "prev_km": _per(_total(before, "meters"), 1000, 1),
            "prev_hours": _per(pseconds, 3600, 2),
            "prev_hhmm": _hhmm(pseconds),
        }
    week_s, prev_s = _total(this_week, "seconds"), _total(prev_week, "seconds")
    out["total_hours"] = _per(week_s, 3600, 2)
    out["total_hhmm"] = _hhmm(week_s)
    out["prev_total_hours"] = _per(prev_s, 3600, 2)
    out["prev_total_hhmm"] = _hhmm(prev_s)
    out["change_pct"] = None
    if week_s is not None and prev_s is not None and prev_s > 0:
        total, prev = week_s / 3600, prev_s / 3600
        out["change_pct"] = sc.rnd((total - prev) / prev * 100)
    return out


def volume_gaps(volume: Dict[str, Any]) -> List[str]:
    """The "missing" paths of a volume section whose activities were read, for values that could not be."""
    keys = ("km", "hours", "prev_km", "prev_hours")
    out = [
        f"volume.{g}.{k}" for g in SPORTS for k in keys if volume[g]["sessions"] is not None and volume[g][k] is None
    ]
    known = volume["run"]["sessions"] is not None
    return out + [f"volume.{k}" for k in ("total_hours", "prev_total_hours") if known and volume[k] is None]


def load_section(now_ts: Dict[str, Any], week_ago_ts: Dict[str, Any]) -> Dict[str, Any]:
    acute = sc.rnd(now_ts.get("acute"))
    chronic = sc.rnd(now_ts.get("chronic"))
    chronic_7d_ago = sc.rnd(week_ago_ts.get("chronic"))
    status = now_ts.get("acwr_status")
    return {
        "acute": acute,
        "chronic": chronic,
        "acwr": sc.rnd(now_ts.get("acwr"), 2),
        "acwr_status": status,
        "acwr_status_en": _label_map(ACWR_STATUS_EN, status),
        "chronic_7d_ago": chronic_7d_ago,
        "chronic_change": chronic - chronic_7d_ago if chronic is not None and chronic_7d_ago is not None else None,
        "optimal_min": sc.rnd(now_ts.get("optimal_min")),
        "optimal_max": sc.rnd(now_ts.get("optimal_max")),
    }


def fitness_section(now_ts: Dict[str, Any]) -> Dict[str, Any]:
    status = now_ts.get("training_status")
    balance = now_ts.get("training_balance")
    return {
        "vo2max_run": sc.rnd(now_ts.get("vo2max_run"), 1),
        "vo2max_bike": sc.rnd(now_ts.get("vo2max_bike"), 1),
        "training_status": status,
        "training_status_en": _label_map(TRAINING_STATUS_EN, status),
        "training_balance": balance,
        "training_balance_en": _label_map(TRAINING_BALANCE_EN, balance),
    }


def plan_section(
    items: Optional[List[Dict[str, Any]]],
    acts: Optional[List[Dict[str, Any]]],
    start: dt.date,
    end: dt.date,
    today: Optional[dt.date] = None,
) -> Dict[str, Any]:
    """{scheduled, due, completed, on_planned_day, moved, upcoming, done_early, linked, completion_pct}.

    For the week start..end. A workout is due when dated up to last =
    min(end, today); later ones are upcoming. sc.match_completion_pairs over
    THIS week's activities only (started from start 00:00 up to last; the
    previous week's never count), at most PLAN_EARLY_DAYS before or
    PLAN_LATE_DAYS after the planned day. completed = due workouts linked by
    Garmin or done in that window; on_planned_day = due workouts linked or
    done on the planned day; moved = completed - on_planned_day. An upcoming
    workout is never matched to an activity; one Garmin already linked counts
    in done_early, not in completed (rules v3), so completion_pct =
    completed / due never passes 100 (null when nothing is due). Without the
    activity list only Garmin's links are known, a lower bound, so completed,
    on_planned_day and moved stay null unless every due workout is linked.
    With DONE_BY_SIZE=on an activity must also be of a fitting size (sc.size_misfit).
    """
    if items is None:
        return {
            "scheduled": None,
            "due": None,
            "completed": None,
            "on_planned_day": None,
            "moved": None,
            "upcoming": None,
            "done_early": None,
            "linked": None,
            "completion_pct": None,
        }
    last = min(end, today) if today is not None else end
    scheduled = len(items)
    due = sum(1 for i in items if i["date"] <= last)
    linked = sum(1 for i in items if i["activity_id"] is not None)
    done_early = sum(1 for i in items if i["date"] > last and i["activity_id"] is not None)
    completed: Optional[int]
    on_planned_day: Optional[int]
    if acts is not None and odd_field(acts, "id"):
        acts = None  # which activity a linked workout names is not known: only Garmin's links count, as below
    if acts is None:
        due_linked = sum(1 for i in items if i["date"] <= last and i["activity_id"] is not None)
        completed = on_planned_day = due if due_linked == due else None
    else:
        week = sorted(
            (a for a in acts if start <= a["date"] <= last), key=lambda a: (a["date"], a.get("start_local") or "")
        )
        # A workout still ahead gets no sport, so no activity can match it; its Garmin link still pairs.
        pairs = sc.match_completion_pairs(
            [
                {
                    "date": i["date"].isoformat(),
                    "sport": sc.completion_sport(i["type"]) if i["date"] <= last else None,
                    "activity_id": i["activity_id"],
                    "seconds": i.get("seconds"),
                    "meters": i.get("meters"),
                }
                for i in items
            ],
            [
                {
                    "date": a["date"].isoformat(),
                    "start": a.get("start_local"),
                    "sport": sc.completion_sport(a["type"]),
                    "id": str(a["id"]) if a["id"] is not None else None,
                    "seconds": a.get("seconds"),
                    "meters": a.get("meters"),
                }
                for a in week
            ],
            max_early_days=PLAN_EARLY_DAYS,
            max_late_days=PLAN_LATE_DAYS,
            not_before=start,
            fits=(lambda item, act: sc.size_misfit(item, act) is not None) if sc.done_by_size() else None,
        )
        done = [(i, p) for i, p in zip(items, pairs) if p is not None and i["date"] <= last]
        completed = len(done)
        on_planned_day = sum(1 for i, p in done if i["activity_id"] is not None or p[1] == 0)
    return {
        "scheduled": scheduled,
        "due": due,
        "completed": completed,
        "on_planned_day": on_planned_day,
        # completed and on_planned_day are None together.
        "moved": completed - cast(int, on_planned_day) if completed is not None else None,
        "upcoming": scheduled - due,
        "done_early": done_early,
        "linked": linked,
        "completion_pct": sc.rnd(completed / due * 100) if due and completed is not None else None,
    }


def body_section(weighs: Optional[List[Dict[str, Any]]], start: dt.date, end: dt.date) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "weight_kg": None,
        "weight_change_kg": None,
        "body_fat_pct": None,
        "weighed_on": None,
        "weighed_on_en": None,
        "compared_with": None,
    }
    if not weighs:
        return out
    key = lambda w: (w["date"], w["order"])  # noqa: E731
    upto_end = [w for w in weighs if w["date"] <= end]
    if not upto_end:
        return out
    latest = max(upto_end, key=key)
    out["weight_kg"] = round(latest["kg"], 1)
    out["body_fat_pct"] = sc.rnd(latest["fat"], 1)
    out["weighed_on"] = latest["date"].isoformat()
    out["weighed_on_en"] = sc.en_date(latest["date"])
    before = [w for w in weighs if w["date"] < start]
    if latest["date"] >= start and before:
        ref = max(before, key=key)
        out["weight_change_kg"] = round(latest["kg"] - ref["kg"], 1)
        out["compared_with"] = ref["date"].isoformat()
    return out


def gear_section(items: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], bool]:
    """items = parse_gear() entries with "stats" -> (gear list, every stats call answered)."""
    out = []
    complete = True
    for item in items:
        meters = sc.dig(item.get("stats"), "totalDistance")
        meters = None if gl.odd_number(meters) else sc.num(meters)
        if meters is None:
            complete = False
        km = meters / 1000 if meters is not None else None
        max_km = item["max_m"] / 1000 if item.get("max_m") else None
        out.append(
            {
                "name": item["name"],
                "type": item["type"],
                "km": sc.rnd(km),
                "max_km": sc.rnd(max_km),
                "pct_of_max": sc.rnd(km / max_km * 100) if km is not None and max_km else None,
            }
        )
    out.sort(key=lambda g: -(g["km"] or 0))
    out.sort(key=lambda g: -(g["pct_of_max"] if g["pct_of_max"] is not None else -1))
    return out, complete


def pick_long_session(
    acts: Optional[List[Dict[str, Any]]], start: dt.date, end: dt.date, min_minutes: Optional[float] = None
) -> Optional[Dict[str, Any]]:
    """The week's longest bike or run lasting at least min_minutes, else None; None too when the duration of one
    of the week's bikes or runs could not be read (that one may be the longest)."""
    min_minutes = THRESHOLDS["long_session_min"] if min_minutes is None else min_minutes
    if not acts:
        return None
    if odd_field([a for a in acts if start <= a["date"] <= end and a["sport"] in ("bike", "run")], "seconds"):
        return None
    candidates = [
        a
        for a in acts
        if start <= a["date"] <= end and a["sport"] in ("bike", "run") and _ge(a["seconds"], min_minutes * 60)
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda a: (a["seconds"], a["start_local"] or ""))


def interpret_decoupling(
    pct: Optional[float], basis: str = "power", thresholds: Optional[Dict[str, Any]] = None
) -> Tuple[Optional[str], Optional[str]]:
    """(code, English) for a decoupling percentage with upstream's sign.

    Negative = heart rate rose relative to output over the session (drift).
    |pct| < stable: stable; up to large: moderate drift; above: large drift.
    Positive beyond stable: output rose relative to heart rate (not drift).
    Judged on the rounded value that is shown.
    """
    if pct is None:
        return None, None
    thresholds = THRESHOLDS if thresholds is None else thresholds
    value = round(pct, 1)
    output = "power" if basis == "power" else "speed"
    if abs(value) < thresholds["decoupling_stable_pct"]:
        return "stable", f"Stable: heart rate stayed in step with {output}"
    if value > 0:
        return "output_rose", f"{output.capitalize()} rose relative to heart rate (not drift)"
    if abs(value) <= thresholds["decoupling_large_pct"]:
        return "moderate_drift", f"Moderate drift: heart rate rose relative to {output}"
    return "large_drift", f"Large drift: heart rate rose a lot relative to {output}"


def _is_indoor(*keys: Any) -> bool:
    return any(isinstance(k, str) and any(m in k.lower() for m in INDOOR_MARKERS) for k in keys)


def effort_steady(
    sport: Any,
    type_key: Any = None,
    *,
    sub_sport: Any = None,
    avg_power: Any = None,
    normalized_power: Any = None,
    ascent_m: Any = None,
    seconds: Any = None,
) -> Optional[bool]:
    """Was the effort even enough for a first-half / second-half decoupling? True / False / None (cannot tell).

    Indoor (activity type or FIT sub-sport) is steady. Outdoors every check the
    data allows must pass: a ride's variability index (normalized / average
    power) <= STEADY_MAX_VI, and for rides and runs the climbing per hour below
    STEADY_MAX_ASCENT_M_PER_H. Any failed check -> False; without the climbing
    (the check every outdoor session needs) -> None.
    """
    if _is_indoor(type_key, sub_sport):
        return True
    limit = STEADY_MAX_ASCENT_M_PER_H.get(sport)
    if limit is None:
        return None
    avg, norm, ascent, secs = sc.num(avg_power), sc.num(normalized_power), sc.num(ascent_m), sc.num(seconds)
    if sport == "bike" and avg and norm and avg > 0 and norm / avg > STEADY_MAX_VI:
        return False
    if ascent is None or not secs or secs <= 0:
        return None
    return ascent / (secs / 3600) < limit


def _details_ascent(rows: List[List[Any]], elev_i: Optional[int]) -> Optional[float]:
    """Metres climbed in the details chart's elevation samples, steps under ELEVATION_NOISE_M ignored; None
    without elevation."""
    if elev_i is None:
        return None
    samples = [sc.num(r[elev_i]) for r in rows if len(r) > elev_i]
    heights = [h for h in samples if h is not None]
    if len(heights) < 2:
        return None
    climbed, anchor = 0.0, heights[0]
    for h in heights[1:]:
        if abs(h - anchor) >= ELEVATION_NOISE_M:
            climbed += max(0.0, h - anchor)
            anchor = h
    return climbed


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _is_index(value: Any) -> bool:
    """A column number of the details chart: a negative one would read another column from the end."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def decoupling_from_details(details: Any, act: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Decoupling from /activity-service/activity/{id}/details (the chart samples).

    Like upstream's _compute_hr_drift: keep samples with output and a heart rate
    above 0, split them in two halves, compare the mean output:HR ratios. The
    chart's halves are by sample count; upstream's are by recorded time since 1.4.4. Power when the samples carry it, else speed (stops
    excluded). Needs DETAILS_MIN_SAMPLES pairs covering at least half the
    samples, so a short sensor stretch is not taken for the whole session.
    "steady" (effort_steady) uses the activity's type and duration (act) and the
    climbing in the chart's elevation samples (directElevation) when present;
    the chart has no normalized power, so a ride's variability is not checked.
    """
    if not isinstance(details, dict):
        return None
    index = {
        d.get("key"): d.get("metricsIndex")
        for d in _list(details.get("metricDescriptors"))
        if isinstance(d, dict) and isinstance(d.get("key"), str) and _is_index(d.get("metricsIndex"))
    }
    rows = [
        r["metrics"]
        for r in _list(details.get("activityDetailMetrics"))
        if isinstance(r, dict) and isinstance(r.get("metrics"), list)
    ]
    hr_i = index.get("directHeartRate")
    if hr_i is None or not rows:
        return None
    for basis, key in (("power", "directPower"), ("speed", "directSpeed")):
        out_i = index.get(key)
        if out_i is None:
            continue
        pairs = []
        for row in rows:
            if len(row) <= max(out_i, hr_i):
                continue
            out, hr = sc.num(row[out_i]), sc.num(row[hr_i])
            if out is None or hr is None or hr <= 0 or out < 0 or (basis == "speed" and out <= 0):
                continue
            pairs.append((out, hr))
        if len(pairs) < max(DETAILS_MIN_SAMPLES, len(rows) / 2) or sum(p for p, _ in pairs) <= 0:
            continue
        mid = len(pairs) // 2

        def ratio(part: List[Tuple[float, float]]) -> float:
            return (sum(p for p, _ in part) / len(part)) / (sum(h for _, h in part) / len(part))

        first, second = ratio(pairs[:mid]), ratio(pairs[mid:])
        if first <= 0:
            continue
        act = act or {}
        steady = effort_steady(
            act.get("sport"),
            act.get("type"),
            seconds=act.get("seconds"),
            ascent_m=_details_ascent(rows, index.get("directElevation")),
        )
        return {"pct": (second - first) / first * 100, "basis": basis, "samples": len(pairs), "steady": steady}
    return None


def long_session_section(
    act: Optional[Dict[str, Any]], drift: Optional[Dict[str, Any]], thresholds: Optional[Dict[str, Any]] = None
) -> Optional[Dict[str, Any]]:
    if act is None:
        return None
    pct = sc.rnd(drift.get("pct"), 1) if drift else None
    basis = drift.get("basis") if drift and pct is not None else None
    steady = drift.get("steady") if drift and pct is not None else None
    code: Optional[str]
    text: Optional[str]
    if steady is False:
        # The number stays (it is what the halves gave) but says nothing about fatigue.
        code, text = "not_applicable", "Uneven effort (hills or coasting): drift is not meaningful"
    else:
        code, text = interpret_decoupling(pct, basis or "power", thresholds)
    return {
        "date": act["date"].isoformat(),
        "date_en": sc.en_date(act["date"]),
        "weekday_en": sc.en_weekday(act["date"]),
        "sport": act["sport"],
        "type": act["type"],
        "name": act["name"],
        "minutes": sc.rnd(act["seconds"] / 60),
        "hhmm": sc.hours_to_hmm(act["seconds"] / 3600),
        "decoupling_pct": pct,
        "interpretation": text,
        "interpretation_code": code,
        "basis": basis,
        "source": drift.get("source") if drift and pct is not None else None,
        "steady": steady,
    }


# --- rules --------------------------------------------------------------------


def _flag(fid: str, level: str, label: str) -> Dict[str, str]:
    return {"id": fid, "level": level, "label_en": label}


def evaluate_flags(status: Dict[str, Any], thresholds: Optional[Dict[str, Any]] = None) -> List[Dict[str, str]]:
    """Weekly flags v1. A rule whose input is missing is skipped, not counted."""
    t = THRESHOLDS if thresholds is None else thresholds
    flags: List[Dict[str, str]] = []
    hrv = status.get("hrv") or {}
    a7, a28, low = hrv.get("avg_7d"), hrv.get("avg_28d"), hrv.get("balanced_low")
    by_trend = a7 is not None and a28 is not None and a7 <= a28 - t["hrv_drop_ms"]
    by_baseline = a7 is not None and low is not None and a7 < low
    if by_trend:
        flags.append(
            _flag(
                "hrv_down",
                "yellow",
                f"HRV down: 7-day average {sc.num_txt(t['hrv_drop_ms'])} ms or more below the 28-day average",
            )
        )
    elif by_baseline:
        flags.append(_flag("hrv_down", "yellow", "HRV down: 7-day average below Garmin's balanced range"))

    short = (status.get("sleep") or {}).get("nights_under_6h")
    if short is not None and short >= t["short_nights"]:
        flags.append(
            _flag(
                "short_nights",
                "yellow",
                f"Short nights: {t['short_nights']} or more nights under {sc.num_txt(t['sleep_h'])} h",
            )
        )

    volume = status.get("volume") or {}
    total, prev = volume.get("total_hours"), volume.get("prev_total_hours")
    if (
        total is not None
        and prev is not None
        and _ge(prev, t["volume_min_prev_h"])
        and _ge(total, t["volume_jump_ratio"] * prev)
    ):
        jump = round((t["volume_jump_ratio"] - 1) * 100)
        flags.append(_flag("volume_jump", "yellow", f"Volume jump: {jump}% or more above last week"))

    if (status.get("load") or {}).get("acwr_status") in t["load_high_status"]:
        flags.append(_flag("load_high", "red", "Load high: Garmin marks ACWR as high"))

    plan = status.get("plan") or {}
    # completion_pct is over the workouts already due (rules v3): those still ahead neither count nor lower it.
    due, pct = plan.get("due"), plan.get("completion_pct")
    if due is None and plan.get("scheduled") is not None:  # a plan section without "due" (built by hand)
        due = plan["scheduled"] - (plan.get("upcoming") or 0)
    if due is not None and pct is not None and due >= t["completion_min_scheduled"] and pct < t["completion_pct"]:
        flags.append(
            _flag(
                "low_completion",
                "yellow",
                f"Low plan completion: under {t['completion_pct']}% of planned workouts done (within a day or two)",
            )
        )

    if any(g.get("pct_of_max") is not None and g["pct_of_max"] >= t["gear_pct"] for g in status.get("gear") or []):
        flags.append(
            _flag(
                "gear_near_limit",
                "yellow",
                f"Gear near end of life: {t['gear_pct']}% or more of its set maximum distance",
            )
        )
    return flags


def compute_level(flags: List[Dict[str, str]], *, hrv_missing: bool, sleep_missing: bool, volume_missing: bool) -> str:
    """As the daily level: red flag -> red; HRV, sleep AND volume missing -> incomplete;
    >= 3 yellow -> red; 1-2 yellow -> yellow; else green."""
    if any(f.get("level") == "red" for f in flags):
        return "red"
    if hrv_missing and sleep_missing and volume_missing:
        return "incomplete"
    yellow = sum(1 for f in flags if f.get("level") == "yellow")
    if yellow >= 3:
        return "red"
    return "yellow" if yellow else "green"
