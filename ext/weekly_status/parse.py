"""Parsing Garmin's raw payloads: HRV, sleep, activities, training status, the calendar, weigh-ins and gear."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional, Tuple

import status_common as sc
import text_hygiene as th

from weekly_status.base import (
    GEAR_EN,
    _first_num,
    _iso_day,
    _str,
)


# --- parsing raw Garmin payloads ----------------------------------------------


def _pos(value: Any) -> Optional[float]:
    """A number above 0, else None: Garmin sends 0 or a negative for "no value" (daily_status._pos_int)."""
    v = sc.num(value)
    return v if v is not None and v > 0 else None


def parse_hrv(raw: Any) -> Dict[str, Any]:
    """hrvSummary of /hrv-service/hrv/{date} (upstream training.py:798-812). The numbers read as the daily
    status reads them: 0 is no value, never a measured 0 ms."""
    summary = sc.dig(raw, "hrvSummary")
    summary = summary if isinstance(summary, dict) else {}
    baseline = summary.get("baseline")
    base = baseline if isinstance(baseline, dict) else {}
    return {
        "weekly_avg": _pos(summary.get("weeklyAvg")),
        "status": _str(summary.get("status")),
        "balanced_low": _pos(base.get("balancedLow")),
        "balanced_upper": _pos(base.get("balancedUpper")),
    }


def parse_sleep(raw: Any, day: dt.date) -> Optional[Dict[str, Any]]:
    """One night filed under `day`, or None when Garmin has no synced night for it."""
    dto = sc.dig(raw, "dailySleepDTO")
    if not isinstance(dto, dict) or dto.get("calendarDate") != day.isoformat():
        return None
    seconds = sc.num(dto.get("sleepTimeSeconds"))
    if seconds is None or seconds <= 0:
        return None
    return {"hours": seconds / 3600.0, "score": sc.num(sc.dig(dto, "sleepScores", "overall", "value"))}


def parse_activities(raw: Any, tz: Any) -> List[Dict[str, Any]]:
    """The activity search list -> [{id, date, start_local, type, sport, name, seconds, meters}].

    "id" is kept for the decoupling call only; it never reaches the result.
    """
    if isinstance(raw, dict):
        raw = raw.get("activityList") or raw.get("activities") or []
    items = raw if isinstance(raw, list) else []
    out: List[Dict[str, Any]] = []
    seen = set()
    for activity in items:
        if not isinstance(activity, dict):
            continue
        aid = activity.get("activityId")
        if aid is not None:
            if aid in seen:
                continue
            seen.add(aid)
        day, started = sc.activity_times(activity, tz)
        if day is None:
            continue
        start_local = started.strftime("%Y-%m-%d %H:%M:%S") if started is not None else None
        type_key = sc.dig(activity, "activityType", "typeKey")
        out.append(
            {
                "id": aid,
                "date": day,
                "start_local": start_local,
                "type": type_key,
                "sport": sc.sport_group(type_key),
                "name": th.name_or_none(activity.get("activityName")),
                "seconds": max(0.0, float(sc.num(activity.get("duration")) or 0.0)),
                "meters": max(0.0, float(sc.num(activity.get("distance")) or 0.0)),
            }
        )
    return out


def _select_device_fallback(latest: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[str], Optional[bool]]:
    """Garmin's primaryTrainingDevice marker, else the first entry (primary tracker unknown)."""
    entries = [(k, v) for k, v in latest.items() if isinstance(v, dict) and v]
    if not entries:
        return {}, None, None
    key, record = next(((k, v) for k, v in entries if v.get("primaryTrainingDevice") is True), entries[0])
    rid = record.get("deviceId")
    return record, (str(rid) if rid is not None else str(key)), None


def _select_device(latest: Any, devices: Any) -> Tuple[Dict[str, Any], Optional[str], Optional[bool]]:
    """The training-status record upstream's get_training_status would read.

    Upstream's _select_training_device (training.py:48-122) prefers the primary
    tracker from get_devices, then Garmin's primaryTrainingDevice marker, then
    the first entry; is_primary is False when the record belongs to another
    device. Without upstream (stdlib tests) the marker / first-entry part runs.
    """
    latest = latest if isinstance(latest, dict) else {}
    try:
        from garmin_mcp.training import _select_training_device
    except ImportError:
        return _select_device_fallback(latest)
    record, reporting_id, _name, is_primary = _select_training_device(latest, devices)
    return (record if isinstance(record, dict) else {}), reporting_id, is_primary


def _balance_record(load_map: Any, reporting_id: Optional[str]) -> Dict[str, Any]:
    """The load-balance record of the reporting device (as upstream: never another device's)."""
    if reporting_id is None or not isinstance(load_map, dict):
        return {}
    for key, data in load_map.items():
        if not isinstance(data, dict) or not data:
            continue
        candidate = str(data["deviceId"]) if data.get("deviceId") is not None else str(key)
        if candidate == reporting_id:
            return data
    return {}


def parse_training_status(raw: Any, devices: Any = None) -> Dict[str, Any]:
    """Load, VO2max, training status and load balance of /metrics-service/.../trainingstatus."""
    raw = raw if isinstance(raw, dict) else {}
    latest = sc.dig(raw, "mostRecentTrainingStatus", "latestTrainingStatusData")
    record, reporting_id, is_primary = _select_device(latest, devices)
    dto = record.get("acuteTrainingLoadDTO")
    # Another device's load is not the athlete's load (upstream drops it the same way).
    dto = dto if isinstance(dto, dict) and is_primary is not False else {}
    balance = _balance_record(
        sc.dig(raw, "mostRecentTrainingLoadBalance", "metricsTrainingLoadBalanceDTOMap"), reporting_id
    )
    return {
        "acute": sc.num(dto.get("dailyTrainingLoadAcute")),
        "chronic": sc.num(dto.get("dailyTrainingLoadChronic")),
        "acwr": sc.acwr_ratio(
            dto.get("dailyTrainingLoadAcute"),
            dto.get("dailyTrainingLoadChronic"),
            dto.get("dailyAcuteChronicWorkloadRatio"),
        ),
        "acwr_status": _str(dto.get("acwrStatus")),
        # Despite the field names, Garmin's optimal band for the ACUTE load: about
        # 0.8x and 1.5x the chronic load (the edges of the optimal ACWR range).
        "optimal_min": sc.num(dto.get("minTrainingLoadChronic")),
        "optimal_max": sc.num(dto.get("maxTrainingLoadChronic")),
        "training_status": _str(record.get("trainingStatusFeedbackPhrase")),
        "vo2max_run": _first_num(sc.dig(raw, "mostRecentVO2Max", "generic"), "vo2MaxPreciseValue", "vo2MaxValue"),
        "vo2max_bike": _first_num(sc.dig(raw, "mostRecentVO2Max", "cycling"), "vo2MaxPreciseValue", "vo2MaxValue"),
        "training_balance": _str(balance.get("trainingBalanceFeedbackPhrase")),
        "other_device": is_primary is False,
    }


def parse_schedule(raw: Any, start: dt.date, end: dt.date) -> Optional[List[Dict[str, Any]]]:
    """Scheduled workouts dated start..end (rest days excluded) -> [{date, sport, type, activity_id}].

    None for an unusable answer. type is workoutType and sport its
    sport_group(), as upstream reads it; activity_id (associatedActivityId)
    stays inside the module.
    """
    if not isinstance(raw, dict) or raw.get("errors") or not isinstance(raw.get("data"), dict):
        return None
    items = raw["data"].get("workoutScheduleSummariesScalar") or []
    if not isinstance(items, list):
        return None
    out = []
    for item in items:
        if not isinstance(item, dict) or item.get("isRestDay"):
            continue
        day = _iso_day(item.get("scheduleDate"))
        if day is None or not start <= day <= end:
            continue
        linked = item.get("associatedActivityId")
        out.append(
            {
                "date": day,
                "sport": sc.sport_group(item.get("workoutType")),
                "type": item.get("workoutType"),
                "activity_id": str(linked) if linked is not None else None,
            }
        )
    return out


def parse_weigh_ins(raw: Any) -> List[Dict[str, Any]]:
    """dailyWeightSummaries[].allWeightMetrics[] -> [{date, order, kg, fat}] (weight is in grams)."""
    out = []
    for day in sc.dig(raw, "dailyWeightSummaries", default=[]) or []:
        for metric in (day.get("allWeightMetrics") or []) if isinstance(day, dict) else []:
            if not isinstance(metric, dict):
                continue
            grams = sc.num(metric.get("weight"))
            date = _iso_day(metric.get("calendarDate")) or _iso_day(day.get("summaryDate"))
            if grams is None or grams <= 0 or date is None:
                continue
            order = _first_num(metric, "timestampGMT", "date", "samplePk") or 0
            out.append({"date": date, "order": order, "kg": grams / 1000.0, "fat": sc.num(metric.get("bodyFat"))})
    return out


def _gear_kind(type_name: Any) -> Optional[str]:
    text = str(type_name or "").lower()
    if "shoe" in text:
        return "shoes"
    if "bike" in text or "bicycle" in text:
        return "bike"
    return None


def parse_gear(raw: Any) -> List[Dict[str, Any]]:
    """Active shoes and bikes, those with a distance limit first, newest first.

    Each item keeps its uuid for the stats call; the uuid never reaches the result.
    """
    items = raw if isinstance(raw, list) else []
    out: List[Dict[str, Any]] = []
    for gear in items:
        if not isinstance(gear, dict):
            continue
        if str(gear.get("gearStatusName") or "").lower() != "active":
            continue
        kind = _gear_kind(gear.get("gearTypeName"))
        # get_gear_stats puts the uuid into its URL path: Garmin's gear uuids are 32 hex digits; any other
        # shape counts as no uuid and the item is left out, as one without a uuid is.
        uuid = sc.path_uuid(gear.get("uuid"), dashless=True)
        if kind is None or not uuid:
            continue
        parts = (th.name_or_none(gear.get("gearMakeName")), th.name_or_none(gear.get("gearModelName")))
        make_model = th.cap(" ".join(p for p in parts if p), th.NAME_MAX)
        name = (
            th.name_or_none(gear.get("displayName"))
            or th.name_or_none(gear.get("customMakeModel"))
            or make_model
            or GEAR_EN[kind]
        )
        max_m = sc.num(gear.get("maximumMeters"))
        out.append(
            {
                "uuid": uuid,
                "name": name,
                "type": kind,
                "max_m": max_m if max_m and max_m > 0 else None,
                "begin": str(gear.get("dateBegin") or ""),
            }
        )
    out.sort(key=lambda g: g["begin"], reverse=True)
    out.sort(key=lambda g: g["max_m"] is None)
    return out
