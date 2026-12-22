"""Assembling the status from Garmin's answers (daily_status_from), the missing paths, and the debug payloads of
include_sources."""

from __future__ import annotations

import copy
import datetime as dt
from typing import Any, Dict, FrozenSet, Iterator, List, Optional, Tuple
from zoneinfo import ZoneInfo

import status_common as sc

from daily_status.consts import (
    ATHLETE_FIELDS,
    COMPANION_FIELDS,
    FLAG_LEVELS,
    KEY_MODE_NULL,
    LEVEL_EN,
    MISSING_SECTIONS,
    NULL_BY_DESIGN,
    RULES_VERSION,
    TEXT_FIELDS,
    THRESHOLDS,
    _ID_SEGMENT_RE,
)
from daily_status.extract import (
    athlete_out,
    extract_hrv,
    extract_load,
    extract_readiness,
    extract_sessions,
    unread_sessions,
    extract_sleep,
    extract_stats,
    hrv_trend_point,
    pick_training_device,
    primary_device_id,
    sleep_hours,
    thresholds_read,
)
from daily_status.rules import (
    evaluate_rules,
    level_and_reason,
    recommend,
    recommendation_en,
    rules_checked,
)
from daily_status.explain import (
    explain_rules,
)


# --- assembling the status ----------------------------------------------------


def _path_value(status: Dict[str, Any], path: str) -> Any:
    return sc.dig(status, *path.split("."))


def daily_status_from(
    payloads: Dict[str, Any],
    *,
    day: dt.date,
    zone: ZoneInfo,
    now: dt.datetime,
    today: Optional[List[Dict[str, Any]]],
    tomorrow: Optional[List[Dict[str, Any]]],
    thresholds: Dict[str, Any] = THRESHOLDS,
    athlete: Optional[Dict[str, Any]] = None,
    athlete_needed: Tuple[str, ...] = (),
    key_mode: bool = False,
) -> Dict[str, Any]:
    """The daily status dict (no sources/debug/text) from raw payloads by source name.

    Sources: stats, sleep, sleep_prev, readiness, hrv, hrv_d1.., training_status,
    activities_prev, activities_today (None = not fetched). today/tomorrow are
    classified workouts with "completed" settled (None = calendar unknown).
    athlete is athlete_thresholds(); athlete_needed lists the thresholds a
    range target needed (a null one is listed in "missing"). key_mode leaves
    KEY_MODE_NULL out of "missing".
    """
    d0 = day.isoformat()
    sleep = extract_sleep(payloads.get("sleep"), d0, zone)
    hrv = extract_hrv(payloads.get("hrv"))
    stats = extract_stats(payloads.get("stats"))
    ready = extract_readiness(
        payloads.get("readiness"),
        d0,
        zone=zone,
        now=now,
        is_today=day == now.date(),
        device_id=primary_device_id(payloads.get("training_status")),
    )
    load = extract_load(payloads.get("training_status"))

    hrv_value = hrv["hrv"] if hrv["hrv"] is not None else sleep["overnight_hrv"]
    recovery = {
        "sleep_hours": sleep["sleep_hours"],
        "sleep_hhmm": sleep["sleep_hhmm"],
        "sleep_hours_prev": sleep_hours(payloads.get("sleep_prev"), (day - dt.timedelta(days=1)).isoformat()),
        "sleep_score": sleep["sleep_score"],
        "rem_min": sleep["rem_min"],
        "deep_min": sleep["deep_min"],
        "awake_min": sleep["awake_min"],
        "sleep_end_local": sleep["sleep_end_local"],
        "hrv": hrv_value,
        "hrv_7d": hrv["hrv_7d"],
        "hrv_delta": hrv_value - hrv["hrv_7d"] if hrv_value is not None and hrv["hrv_7d"] is not None else None,
        "hrv_status": hrv["hrv_status"],
        "hrv_range": hrv["hrv_range"],
        "rhr": stats["rhr"],
        "rhr_7d": stats["rhr_7d"],
        "rhr_delta": stats["rhr"] - stats["rhr_7d"]
        if stats["rhr"] is not None and stats["rhr_7d"] is not None
        else None,
        "readiness": ready["readiness"],
        "readiness_level": ready["readiness_level"],
        "readiness_at": ready["readiness_at"],
        "readiness_context": ready["readiness_context"],
        "readiness_latest": ready["readiness_latest"],
        "recovery_hours": ready["recovery_hours"],
        "recovery_hours_at": ready["recovery_hours_at"],
        "body_battery": stats["body_battery"],
        "body_battery_wake": stats["body_battery_wake"],
        "stress_avg": stats["stress_avg"],
        "spo2_avg": sleep["spo2_avg"],
        "spo2_min": sleep["spo2_min"],
        "resp_sleep_avg": sleep["resp_sleep_avg"],
    }
    load_out = dict(load)
    load_out["readiness_acute_load"] = ready["acute_load"]
    load_out["yesterday"] = extract_sessions(payloads.get("activities_prev"))

    days = int(thresholds["hrv_trend_days"])
    trend = [hrv_trend_point(payloads.get("hrv"))]
    trend += [hrv_trend_point(payloads.get(f"hrv_d{i}")) for i in range(1, days)]
    in_range: List[str] = []
    flags, rule_missing = evaluate_rules(recovery, load_out, today, trend, thresholds, in_range)
    in_range.sort(key=list(FLAG_LEVELS).index)
    level, level_reason = level_and_reason(flags, recovery)
    code = recommend(level, flags, today)
    explain = explain_rules(recovery, load_out, trend, flags, thresholds)

    status: Dict[str, Any] = {
        "kind": "daily_status",
        "rules_version": RULES_VERSION,
        "date": d0,
        "weekday_en": sc.en_weekday(day),
        "generated_at": now.replace(microsecond=0).isoformat(),
        "tz": zone.key,
        "level": level,
        "level_en": LEVEL_EN[level],
        # 1.3.0: which branch of the level rule decided, and the flags it counted; never read by the rules.
        "level_reason": level_reason,
        "recommendation": code,
        "recommendation_en": recommendation_en(code, today),
        "recovery": recovery,
        "load": load_out,
        "today": today,
        # Finished activities of the date (any sport, planned or not); never read by the rules.
        "today_done": extract_sessions(payloads.get("activities_today"), start=True),
        "tomorrow": tomorrow,
        "flags": flags,
        # 1.2.4: the rules that had every input and fired no flag (evaluate_rules); never read by the rules.
        "in_range": in_range,
        # 1.3.2: each fired flag's value, threshold, margin and smallest change to clear it (explain_rules), [] with no
        # flag; never read by the rules.
        "explain": explain,
        # 1.4.5: how many rules had their values, so a green on one night of sleep does not read as nine checks.
        "rules_checked": rules_checked(flags, in_range, today),
        "missing": [],
        "thresholds": copy.deepcopy(thresholds),
        "thresholds_athlete": athlete_out(athlete),
        "thresholds_read": thresholds_read(athlete_needed, athlete),
    }
    missing = [p for p in TEXT_FIELDS if _path_value(status, p) is None]
    missing += [p for p in rule_missing if p not in missing]
    for key, workouts in (("today", today), ("tomorrow", tomorrow)):
        for i, w in enumerate(workouts or []):
            if w.get("structured") is None:
                missing.append(f"{key}[{i}].structured")
    for key, field in ATHLETE_FIELDS:
        if key in athlete_needed and (athlete or {}).get(key) is None:
            missing.append(f"thresholds_athlete.{field}")
    missing += [p for p in missing_paths(status, key_mode=key_mode) if p not in missing]
    missing += unread_sessions(payloads.get("activities_prev"), "load.yesterday")
    missing += unread_sessions(payloads.get("activities_today"), "today_done")
    status["missing"] = missing
    return status


def _null_paths(value: Any, path: str) -> Iterator[str]:
    """Paths of the null fields under value (dicts are walked; lists and their items are not)."""
    if value is None:
        yield path
    elif isinstance(value, dict):
        for key, sub in value.items():
            yield from _null_paths(sub, f"{path}.{key}")


def missing_paths(status: Dict[str, Any], *, key_mode: bool = False) -> List[str]:
    """Every null field of the MISSING_SECTIONS, in answer order, less the ones null by design.

    Left out: NULL_BY_DESIGN; KEY_MODE_NULL in key mode; a COMPANION_FIELDS
    timestamp whose value is null too (the value itself is listed).
    """
    skip = NULL_BY_DESIGN | (KEY_MODE_NULL if key_mode else frozenset())
    out = []
    for section in MISSING_SECTIONS:
        for path in _null_paths(status.get(section), section):
            companion = COMPANION_FIELDS.get(path)
            if path in skip or (companion is not None and _path_value(status, companion) is None):
                continue
            out.append(path)
    return out


# --- debug payloads (include_sources) -----------------------------------------

_SLIM_SLEEP = {
    "dailySleepDTO": {
        "calendarDate": None,
        "sleepTimeSeconds": None,
        "deepSleepSeconds": None,
        "remSleepSeconds": None,
        "awakeSleepSeconds": None,
        "sleepEndTimestampLocal": None,
        "sleepEndTimestampGMT": None,
        "averageRespirationValue": None,
        "sleepScores": {"overall": {"value": None}},
    },
    "avgOvernightHrv": None,
    "wellnessSpO2SleepSummaryDTO": {"averageSpo2": None, "lowestSpo2": None},
}
_SLIM_HRV = {
    "hrvSummary": {
        "calendarDate": None,
        "lastNightAvg": None,
        "weeklyAvg": None,
        "status": None,
        "baseline": {"lowUpper": None, "balancedLow": None, "balancedUpper": None},
    }
}
_SLIM_ACTIVITIES = [
    {
        "activityType": {"typeKey": None},
        "startTimeLocal": None,
        "duration": None,
        "distance": None,
        "averageHR": None,
        "maxHR": None,
        "activityTrainingLoad": None,
        "aerobicTrainingEffect": None,
        "anaerobicTrainingEffect": None,
    }
]
_SLIM_SPECS: Dict[str, Any] = {
    "stats": {
        "calendarDate": None,
        "restingHeartRate": None,
        "lastSevenDaysAvgRestingHeartRate": None,
        "bodyBatteryMostRecentValue": None,
        "bodyBatteryAtWakeTime": None,
        "averageStressLevel": None,
    },
    "sleep": _SLIM_SLEEP,
    "sleep_prev": _SLIM_SLEEP,
    "readiness": [
        {
            "calendarDate": None,
            "timestamp": None,
            "timestampLocal": None,
            "inputContext": None,
            "score": None,
            "level": None,
            "sleepScore": None,
            "recoveryTime": None,
            "recoveryTimeChangePhrase": None,
            "acuteLoad": None,
        }
    ],
    "hrv": _SLIM_HRV,
    "schedule": {
        "data": {
            "workoutScheduleSummariesScalar": [
                {
                    "scheduleDate": None,
                    "workoutType": None,
                    "estimatedDurationInSecs": None,
                    "estimatedDistanceInMeters": None,
                    "isRestDay": None,
                }
            ]
        }
    },
    "activities_prev": _SLIM_ACTIVITIES,
    "activities_today": _SLIM_ACTIVITIES,
    # Body weight and power-to-weight are left out on purpose.
    "lactate_threshold": {
        "speed_and_heart_rate": {"calendarDate": None, "speed": None, "heartRate": None, "heartRateCycling": None},
        "power": {"calendarDate": None, "functionalThresholdPower": None, "sport": None, "isStale": None},
    },
    "cycling_ftp": {
        "calendarDate": None,
        "functionalThresholdPower": None,
        "sport": None,
        "isStale": None,
        "biometricSourceType": None,
    },
}
_SLIM_DEVICE = {
    "calendarDate": None,
    "primaryTrainingDevice": None,
    "trainingStatusFeedbackPhrase": None,
    "acuteTrainingLoadDTO": {
        "dailyTrainingLoadAcute": None,
        "dailyTrainingLoadChronic": None,
        "dailyAcuteChronicWorkloadRatio": None,
        "acwrStatus": None,
        "acwrPercent": None,
    },
}
# Curated workout keys that name or identify rather than describe the workout.
_WORKOUT_DROP_KEYS = frozenset({"id", "uuid", "name", "description", "created_date", "updated_date", "provider"})


def _slim(obj: Any, spec: Any) -> Any:
    """Keep only the spec's keys (a whitelist, so no identifier slips through)."""
    if spec is None:
        return None if isinstance(obj, (dict, list)) else obj
    if isinstance(spec, list):
        if isinstance(obj, dict):
            obj = [obj]
        return [_slim(x, spec[0]) for x in obj[:20]] if isinstance(obj, list) else None
    if not isinstance(obj, dict):
        return None
    return {k: _slim(obj[k], sub) for k, sub in spec.items() if k in obj}


def _drop_keys(obj: Any, drop: FrozenSet[str]) -> Any:
    if isinstance(obj, dict):
        return {k: _drop_keys(v, drop) for k, v in obj.items() if k not in drop}
    if isinstance(obj, list):
        return [_drop_keys(x, drop) for x in obj]
    return obj


def safe_key_paths(raw: Any) -> List[str]:
    """status_common.key_paths with id-like keys masked.

    Garmin keys some maps by device id (latestTrainingStatusData.<id>), so a
    key path can carry an identifier.
    """
    out: List[str] = []
    for path in sc.key_paths(raw):
        parts = []
        for seg in path.split("."):
            core = seg.rstrip("[]")
            parts.append("<id>" + seg[len(core) :] if _ID_SEGMENT_RE.match(core) else seg)
        masked = ".".join(parts)
        if masked not in out:
            out.append(masked)
    return out


def _debug_entry(name: str, raw: Any, curated: Any = None) -> Dict[str, Any]:
    if name.startswith("workout_"):
        slim = _drop_keys(curated, _WORKOUT_DROP_KEYS) if isinstance(curated, dict) else None
    elif name == "training_status":
        latest = sc.dig(raw, "mostRecentTrainingStatus", "latestTrainingStatusData")
        devices = [v for v in latest.values() if isinstance(v, dict) and v] if isinstance(latest, dict) else []
        slim = {"devices": len(devices), "selected": _slim(pick_training_device(latest), _SLIM_DEVICE)}
    else:
        spec = _SLIM_SPECS.get(name) or (_SLIM_HRV if name.startswith("hrv") else None)
        if isinstance(spec, dict) and isinstance(raw, list):
            spec = [spec]  # get_cycling_ftp may answer with a list of records
        slim = _slim(raw, spec) if spec is not None else None
    return {"slim": slim, "keys": safe_key_paths(raw)}
