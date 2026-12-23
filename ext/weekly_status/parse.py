"""Parsing Garmin's raw payloads: HRV, sleep, activities, training status, the calendar, weigh-ins and gear."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional, Tuple

import garmin_lists as gl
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
    return v if v is not None and 0 < v <= sc.INT_MAX else None


def _measured(value: Any) -> Optional[float]:
    """A number a sensor or a person could have given, else None (gl.odd_number: 1e308 is no reading)."""
    return None if gl.odd_number(value) else sc.num(value)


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
    seconds = _pos(dto.get("sleepTimeSeconds"))
    if seconds is None:
        return None
    return {"hours": seconds / 3600.0, "score": _measured(sc.dig(dto, "sleepScores", "overall", "value"))}


def parse_activities(raw: Any, tz: Any) -> List[Dict[str, Any]]:
    """The activity search list -> [{id, date, start_local, type, sport, name, seconds, meters}].

    "id" is kept for the decoupling call only; it never reaches the result. An item whose duration or distance is
    there but cannot be read holds 0.0 for it and names it in "odd": a total it belongs to is not known.
    """
    if isinstance(raw, dict):
        raw = raw.get("activityList") or raw.get("activities") or []
    items = raw if isinstance(raw, list) else []
    out: List[Dict[str, Any]] = []
    seen = set()
    for activity in items:
        if not isinstance(activity, dict):
            continue
        aid = gl.list_id(activity.get("activityId"))
        if aid is not None:
            if aid in seen:
                continue
            seen.add(aid)
        day, started = sc.activity_times(activity, tz)
        if day is None:
            continue
        start_local = started.strftime("%Y-%m-%d %H:%M:%S") if started is not None else None
        type_key = sc.dig(activity, "activityType", "typeKey")
        item = {
            "id": aid,
            "date": day,
            "start_local": start_local,
            "type": type_key,
            "sport": sc.sport_group(type_key),
            "name": th.name_or_none(activity.get("activityName")),
            "seconds": gl.amount(activity.get("duration"))[0],
            "meters": gl.amount(activity.get("distance"))[0],
        }
        odd = gl.odd_amounts(activity, {"seconds": "duration", "meters": "distance"})
        if gl.odd_id(activity.get("activityId")):
            odd += ("id",)  # Garmin's link from a planned workout cannot be followed to it
        if odd:
            item["odd"] = odd
        out.append(item)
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
    # With a record or its marker unreadable, another device's load could be taken for the athlete's: none then.
    for record in latest.values():
        marker = record.get("primaryTrainingDevice") if isinstance(record, dict) else None
        no_marker = gl.absent(marker) or isinstance(marker, (int, float)) and marker == 0
        if not (gl.absent(record) or isinstance(record, dict)) or not (no_marker or isinstance(marker, bool)):
            return {}, None, None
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
        "acute": _measured(dto.get("dailyTrainingLoadAcute")),
        "chronic": _measured(dto.get("dailyTrainingLoadChronic")),
        "acwr": sc.acwr_ratio(
            dto.get("dailyTrainingLoadAcute"),
            dto.get("dailyTrainingLoadChronic"),
            dto.get("dailyAcuteChronicWorkloadRatio"),
        ),
        "acwr_status": _str(dto.get("acwrStatus")),
        # Despite the field names, Garmin's optimal band for the ACUTE load: about
        # 0.8x and 1.5x the chronic load (the edges of the optimal ACWR range).
        "optimal_min": _measured(dto.get("minTrainingLoadChronic")),
        "optimal_max": _measured(dto.get("maxTrainingLoadChronic")),
        "training_status": _str(record.get("trainingStatusFeedbackPhrase")),
        "vo2max_run": _first_num(sc.dig(raw, "mostRecentVO2Max", "generic"), "vo2MaxPreciseValue", "vo2MaxValue"),
        "vo2max_bike": _first_num(sc.dig(raw, "mostRecentVO2Max", "cycling"), "vo2MaxPreciseValue", "vo2MaxValue"),
        "training_balance": _str(balance.get("trainingBalanceFeedbackPhrase")),
        "other_device": is_primary is False,
    }


def _odd_entry(item: Any) -> bool:
    """True for a calendar entry with a field that is there and is not what it should be (absent, null and "" are
    normal, and so are a text that is no date and a link to 0)."""
    if not isinstance(item, dict):
        return True
    kinds = {"isRestDay": (bool, int), "scheduleDate": (str,), "workoutType": (str,)}
    if any(not gl.absent(item.get(key)) and not isinstance(item[key], kind) for key, kind in kinds.items()):
        return True
    return gl.odd_id(item.get("associatedActivityId"))


def parse_schedule(raw: Any, start: dt.date, end: dt.date) -> Optional[List[Dict[str, Any]]]:
    """Scheduled workouts dated start..end (rest days excluded) -> [{date, sport, type, activity_id, seconds, meters}].

    None for an unusable answer, and for one with an entry whose day, type or
    link cannot be read: a count without it would be wrong. type is workoutType and sport its
    sport_group(), as upstream reads it; activity_id (associatedActivityId)
    stays inside the module. seconds and meters are the calendar's estimates (None without one), read only by
    the size rule (DONE_BY_SIZE=on).
    """
    if not isinstance(raw, dict) or raw.get("errors") or not isinstance(raw.get("data"), dict):
        return None
    items = raw["data"].get("workoutScheduleSummariesScalar")
    items = [] if gl.absent(items) else items
    if not isinstance(items, list):
        return None
    out = []
    for item in items:
        if _odd_entry(item):
            return None
        if item.get("isRestDay"):
            continue
        day = _iso_day(item.get("scheduleDate"))
        if day is None or not start <= day <= end:
            continue
        linked = sc.path_int_id(item.get("associatedActivityId"))
        out.append(
            {
                "date": day,
                "sport": sc.sport_group(item.get("workoutType")),
                "type": item.get("workoutType"),
                "activity_id": str(linked) if linked is not None else None,
                "seconds": _pos(item.get("estimatedDurationInSecs")),
                "meters": _pos(item.get("estimatedDistanceInMeters")),
            }
        )
    return out


def parse_weigh_ins(raw: Any) -> List[Dict[str, Any]]:
    """dailyWeightSummaries[].allWeightMetrics[] -> [{date, order, kg, fat}] (weight is in grams)."""
    out: List[Dict[str, Any]] = []
    days = sc.dig(raw, "dailyWeightSummaries")
    for day in days if isinstance(days, list) else []:
        metrics = day.get("allWeightMetrics") if isinstance(day, dict) else None
        for metric in metrics if isinstance(metrics, list) else []:
            if not isinstance(metric, dict):
                continue
            grams = _pos(metric.get("weight"))
            date = _iso_day(metric.get("calendarDate")) or _iso_day(day.get("summaryDate"))
            if grams is None or date is None:
                continue
            order = _first_num(metric, "timestampGMT", "date", "samplePk") or 0
            out.append({"date": date, "order": order, "kg": grams / 1000.0, "fat": _measured(metric.get("bodyFat"))})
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
        max_m = _pos(gear.get("maximumMeters"))
        out.append(
            {
                "uuid": uuid,
                "name": name,
                "type": kind,
                "max_m": max_m,
                "begin": str(gear.get("dateBegin") or ""),
            }
        )
    out.sort(key=lambda g: g["begin"], reverse=True)
    out.sort(key=lambda g: g["max_m"] is None)
    return out


# --- what could not be read -----------------------------------------------------
#
# Absent, null and "" are normal and need no word: a night without a sync, a weigh-in without body fat. A value that is
# there and is something else than it should be is left out above; these say so, for the report's "missing".


def _off(value: Any, kind: Any) -> bool:
    """True for a value that is there and is not of its kind (a type, or "number")."""
    if gl.absent(value):
        return False
    return gl.odd_number(value) if kind == "number" else not isinstance(value, kind)


def _off_path(raw: Any, path: Tuple[str, ...], kind: Any) -> bool:
    """True when the value at `path`, or an object on the way to it, is there and is not of its kind."""
    node = raw
    for key in path:
        if _off(node, dict):
            return True
        node = (node or {}).get(key)
    return _off(node, kind)


def hrv_odd(raw: Any) -> bool:
    paths = (("hrvSummary", "weeklyAvg"), ("hrvSummary", "baseline", "balancedLow"))
    return any(_off_path(raw, path, "number") for path in paths)


def sleep_odd(raw: Any) -> bool:
    checks = (
        (("dailySleepDTO", "calendarDate"), str),
        (("dailySleepDTO", "sleepTimeSeconds"), "number"),
        (("dailySleepDTO", "sleepScores", "overall", "value"), "number"),
    )
    return any(_off_path(raw, path, kind) for path, kind in checks)


def weigh_ins_odd(raw: Any) -> bool:
    if _off_path(raw, ("dailyWeightSummaries",), list):
        return True
    for day in sc.dig(raw, "dailyWeightSummaries") or []:
        if not isinstance(day, dict) or _off(day.get("allWeightMetrics"), list):
            return True
        if any(not isinstance(m, dict) or _off(m.get("weight"), "number") for m in day.get("allWeightMetrics") or []):
            return True
    return False


def gear_odd(raw: Any) -> bool:
    words = ("gearStatusName", "gearTypeName", "uuid")
    return isinstance(raw, list) and any(
        not isinstance(gear, dict)
        or any(_off(gear.get(key), str) for key in words)
        or _off(gear.get("maximumMeters"), "number")
        for gear in raw
    )
