"""Small helpers, and what the report reads from Garmin's answers: sleep, the daily summary, HRV, readiness,
training load, the day's sessions and the athlete's thresholds."""

from __future__ import annotations

import datetime as dt
import importlib
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple
from zoneinfo import ZoneInfo

import garmin_lists as gl
import status_common as sc
import text_hygiene as th

from daily_status.consts import (
    ATHLETE_FIELDS,
    _LT_SPEED_MPS_BAND,
)


# --- small helpers ------------------------------------------------------------


def _text(value: Any) -> Optional[str]:
    """A non-empty stripped string, else None."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def scalar(value: Any) -> Any:
    """value, or None for a list or an object where Garmin sends one value (an id, a code): it cannot be looked up."""
    return None if isinstance(value, (list, dict)) else value


def _status_code(value: Any) -> Optional[str]:
    text = _text(value)
    return text.upper() if text else None


def _pos_int(value: Any) -> Optional[int]:
    """Rounded positive number (Garmin sends 0 or negatives for "no value")."""
    v = sc.num(value)
    return int(round(v)) if v is not None and v > 0 else None


def _nonneg_int(value: Any) -> Optional[int]:
    v = sc.num(value)
    return int(round(v)) if v is not None and v >= 0 else None


def _minutes(seconds: Any) -> Optional[int]:
    v = sc.num(seconds)
    return int(round(v / 60)) if v is not None and v >= 0 else None


def _km(meters: Any) -> Optional[float]:
    v = sc.num(meters)
    return round(v / 1000, 1) if v is not None and v >= 0 else None


def _effect(value: Any) -> Optional[float]:
    """A training effect, one decimal."""
    v = sc.num(value)
    return round(v, 1) if v is not None and v >= 0 else None


def _first_positive(*values: Any) -> Optional[float]:
    for value in values:
        v = sc.num(value)
        if v is not None and v > 0:
            return v
    return None


def _fmt_threshold(value: Any) -> str:
    """6 -> '6', 1.5 -> '1.5', 6.0 -> '6' (thresholds as written in labels)."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _upstream(module: str, name: str) -> Optional[Callable[..., Any]]:
    """garmin_mcp.<module>.<name>, or None when garmin_mcp is not installed (unit tests)."""
    try:
        mod = importlib.import_module(f"garmin_mcp.{module}")
    except ImportError:
        return None
    return getattr(mod, name, None)


def _hours_from_minutes_fallback(minutes: Any, phrase: Any = None) -> Optional[float]:
    """Stand-in with the contract of upstream's _hours_from_recovery_minutes.

    Used only when garmin_mcp is not importable (plain unit tests); the
    server always uses upstream's (selfcheck() makes sure it exists).
    """
    if phrase == "REACHED_ZERO":
        return 0.0
    v = sc.num(minutes)
    if v is None or v < 0:
        return None
    return round(float(v) / 60.0, 1)


def _hours_from_recovery_minutes(minutes: Any, phrase: Any) -> Optional[float]:
    fn = _upstream("health_wellness", "_hours_from_recovery_minutes") or _hours_from_minutes_fallback
    return fn(minutes if sc.num(minutes) is not None else None, phrase)


def _lt_speed_fallback(value: Any) -> Optional[float]:
    """Stand-in for upstream's training._lactate_threshold_speed_mps (plain unit tests).

    Garmin sends the lactate-threshold speed in cm/ms: m/s = raw x 10.
    """
    v = sc.num(value)
    return v * 10 if v else None


def lt_speed_mps(raw: Any) -> Optional[float]:
    """Running lactate-threshold speed in m/s from Garmin's raw value, or None."""
    v = sc.num(raw)
    if v is None or v <= 0:
        return None
    fn = _upstream("training", "_lactate_threshold_speed_mps") or _lt_speed_fallback
    mps = sc.num(fn(v))
    low, high = _LT_SPEED_MPS_BAND
    return mps if mps is not None and low <= mps <= high else None


def pace_min_km(speed_mps: Any) -> Optional[str]:
    """3.7 m/s -> "4:30" (minutes per km)."""
    v = sc.num(speed_mps)
    if v is None or v <= 0:
        return None
    seconds = int(round(1000 / v))
    return f"{seconds // 60}:{seconds % 60:02d}"


# --- extraction: sleep --------------------------------------------------------


def night(payload: Any, day: str) -> Optional[Dict[str, Any]]:
    """dailySleepDTO of the night that ended on `day`, or None.

    Garmin files a night under its wake date and answers with an empty shell
    (no sleep seconds) until the phone has synced; a DTO of another calendar
    date is not this night either.
    """
    dto = sc.dig(payload, "dailySleepDTO")
    if not isinstance(dto, dict):
        return None
    seconds = sc.num(dto.get("sleepTimeSeconds"))
    if seconds is None or seconds <= 0:
        return None
    if dto.get("calendarDate") != day:
        return None
    return dto


def _clock(value: Any, *, local: bool, zone: ZoneInfo) -> Optional[str]:
    """HH:MM from a Garmin timestamp: epoch ms or an ISO string.

    *TimestampLocal epoch values are the local wall clock written as if it
    were UTC, so they are formatted in UTC; GMT values are converted to zone.
    """
    v = sc.num(value)
    if v is not None and v > 0:
        try:
            moment = dt.datetime.fromtimestamp(v / 1000, dt.timezone.utc)
        except (OverflowError, ValueError, OSError):
            return None
        return (moment if local else moment.astimezone(zone)).strftime("%H:%M")
    parsed = sc.parse_garmin_time(value)
    if parsed is None:
        return None
    if not local:
        parsed = parsed.replace(tzinfo=dt.timezone.utc).astimezone(zone)
    return parsed.strftime("%H:%M")


def sleep_end_local(dto: Optional[Dict[str, Any]], zone: ZoneInfo) -> Optional[str]:
    if not isinstance(dto, dict):
        return None
    return _clock(dto.get("sleepEndTimestampLocal"), local=True, zone=zone) or _clock(
        dto.get("sleepEndTimestampGMT"), local=False, zone=zone
    )


def sleep_hours(payload: Any, day: str) -> Optional[float]:
    dto = night(payload, day)
    return sc.sleep_hours(dto["sleepTimeSeconds"] / 3600) if dto else None


def extract_sleep(payload: Any, day: str, zone: ZoneInfo) -> Dict[str, Any]:
    """Sleep fields of the night that ended on `day` (all None when not synced)."""
    out: Dict[str, Any] = {
        "sleep_hours": None,
        "sleep_hhmm": None,
        "sleep_score": None,
        "rem_min": None,
        "deep_min": None,
        "awake_min": None,
        "sleep_end_local": None,
        "spo2_avg": None,
        "spo2_min": None,
        "resp_sleep_avg": None,
        "overnight_hrv": None,
    }
    dto = night(payload, day)
    if dto is None:
        return out
    seconds = dto["sleepTimeSeconds"]
    out["sleep_hours"] = sc.sleep_hours(seconds / 3600)
    out["sleep_hhmm"] = sc.hours_to_hmm(seconds / 3600)
    out["sleep_score"] = _pos_int(sc.dig(dto, "sleepScores", "overall", "value"))
    out["rem_min"] = _minutes(dto.get("remSleepSeconds"))
    out["deep_min"] = _minutes(dto.get("deepSleepSeconds"))
    out["awake_min"] = _minutes(dto.get("awakeSleepSeconds"))
    out["sleep_end_local"] = sleep_end_local(dto, zone)
    out["spo2_avg"] = _pos_int(sc.dig(payload, "wellnessSpO2SleepSummaryDTO", "averageSpo2"))
    out["spo2_min"] = _pos_int(sc.dig(payload, "wellnessSpO2SleepSummaryDTO", "lowestSpo2"))
    resp = sc.num(dto.get("averageRespirationValue"))
    out["resp_sleep_avg"] = round(resp, 1) if resp is not None and resp > 0 else None
    out["overnight_hrv"] = _pos_int(sc.dig(payload, "avgOvernightHrv"))
    return out


# --- extraction: daily summary, HRV, readiness, load, activities --------------


def extract_stats(payload: Any) -> Dict[str, Any]:
    p = payload if isinstance(payload, dict) else {}
    return {
        "rhr": _pos_int(p.get("restingHeartRate")),
        # Garmin's 7-day average probably includes today; accepted.
        "rhr_7d": _pos_int(p.get("lastSevenDaysAvgRestingHeartRate")),
        # The day's latest value (for a past date: its last reading, not the morning's).
        "body_battery": _nonneg_int(p.get("bodyBatteryMostRecentValue")),
        "body_battery_wake": _nonneg_int(p.get("bodyBatteryAtWakeTime")),
        # Whole-day average (so far, for today). Negative values mean "not enough data".
        "stress_avg": _nonneg_int(p.get("averageStressLevel")),
    }


def extract_hrv(payload: Any) -> Dict[str, Any]:
    summary = sc.dig(payload, "hrvSummary")
    s = summary if isinstance(summary, dict) else {}
    baseline = s.get("baseline")
    hrv_range = None
    if isinstance(baseline, dict):
        hrv_range = {
            "low_upper": _pos_int(baseline.get("lowUpper")),
            "balanced_low": _pos_int(baseline.get("balancedLow")),
            "balanced_upper": _pos_int(baseline.get("balancedUpper")),
        }
    return {
        "hrv": _pos_int(s.get("lastNightAvg")),
        "hrv_7d": _pos_int(s.get("weeklyAvg")),
        "hrv_status": _status_code(s.get("status")),
        "hrv_range": hrv_range,
    }


def hrv_trend_point(payload: Any) -> Optional[Tuple[int, int]]:
    """(weeklyAvg, baseline.balancedLow) of one day, or None if either is missing."""
    s = sc.dig(payload, "hrvSummary")
    if not isinstance(s, dict):
        return None
    weekly = _pos_int(s.get("weeklyAvg"))
    low = _pos_int(sc.dig(s, "baseline", "balancedLow"))
    if weekly is None or low is None:
        return None
    return weekly, low


def readiness_snapshots(payload: Any, day: str) -> List[Dict[str, Any]]:
    """Training Readiness snapshots of `day` that carry a score, newest first."""
    if isinstance(payload, dict):
        items: List[Any] = [payload]
    elif isinstance(payload, list):
        items = payload
    else:
        items = []
    snaps = [
        s for s in items if isinstance(s, dict) and s.get("calendarDate") == day and sc.num(s.get("score")) is not None
    ]
    # The ISO strings sort chronologically; GMT first, since the local clock
    # of a travelling watch can run out of order.
    snaps.sort(key=lambda s: str(s.get("timestamp") or s.get("timestampLocal") or ""), reverse=True)
    return snaps


# Training Readiness inputContext values: when Garmin wrote the row.
WAKEUP_CONTEXT = "AFTER_WAKEUP_RESET"
POST_EXERCISE_CONTEXT = "AFTER_POST_EXERCISE_RESET"
REALTIME_CONTEXT = "UPDATE_REALTIME_VARIABLES"
# recovery.readiness_context: which kind of row the readiness score came from. Usually "wake_up"; without a
# wake-up row (the watch not worn overnight) morning_snapshot falls back to a newer row, and the context says so.
READINESS_CONTEXTS: Dict[Any, str] = {
    WAKEUP_CONTEXT: "wake_up",
    POST_EXERCISE_CONTEXT: "post_exercise",
    REALTIME_CONTEXT: "realtime",
}
_READINESS_CONTEXT_EN = {"wake_up": "at wake-up", "post_exercise": "after a workout", "realtime": "during the day"}


def _pre_sleep_row(snap: Dict[str, Any]) -> bool:
    """A realtime row written before the night was scored (it has no sleep score).

    Garmin writes one just after midnight; it describes yesterday evening,
    not this morning.
    """
    return snap.get("inputContext") == REALTIME_CONTEXT and sc.num(snap.get("sleepScore")) is None


def morning_snapshot(snaps: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The row that holds the morning's readiness, from snaps (newest first), or None.

    The newest wake-up row; until there is one, the newest row that is not a
    pre-sleep realtime row (a post-exercise row counts). None = no morning
    readiness yet.
    """
    for snap in snaps:
        if snap.get("inputContext") == WAKEUP_CONTEXT:
            return snap
    for snap in snaps:
        if not _pre_sleep_row(snap):
            return snap
    return None


def snapshot_time(snap: Dict[str, Any], zone: ZoneInfo) -> Optional[dt.datetime]:
    """When a readiness snapshot was taken, as an aware datetime.

    The GMT "timestamp" is used when present. "timestampLocal" is the
    watch's wall clock: reading it in the report's zone is off by the
    offset whenever the watch is in another time zone, so it is only the
    fallback.
    """
    gmt = snap.get("timestamp")
    v = sc.num(gmt)
    if v is not None and v > 0:
        try:
            return dt.datetime.fromtimestamp(v / 1000, dt.timezone.utc)
        except (OverflowError, ValueError, OSError):
            return None
    parsed = sc.parse_garmin_time(gmt)
    if parsed is not None:
        return parsed.replace(tzinfo=dt.timezone.utc)
    local = sc.parse_garmin_time(snap.get("timestampLocal"))
    return local.replace(tzinfo=zone) if local is not None else None


def _snapshot_clock(snap: Dict[str, Any], zone: ZoneInfo) -> Optional[str]:
    """Local HH:MM (in zone) of a readiness snapshot, or None."""
    taken = snapshot_time(snap, zone)
    return taken.astimezone(zone).strftime("%H:%M") if taken is not None else None


def primary_device_id(training_status: Any) -> Optional[str]:
    """Id of the device Garmin marks as the primary training device, or None.

    Internal only: it selects that watch's readiness rows and never reaches
    the status.
    """
    latest = sc.dig(training_status, "mostRecentTrainingStatus", "latestTrainingStatusData")
    if not isinstance(latest, dict):
        return None
    for key, record in latest.items():
        if isinstance(record, dict) and record.get("primaryTrainingDevice") is True:
            device = record.get("deviceId")
            return str(device if device is not None else key)
    return None


def extract_readiness(
    payload: Any,
    day: str,
    *,
    zone: ZoneInfo,
    now: dt.datetime,
    is_today: bool,
    device_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Readiness of the morning; acute load and recovery hours from the newest snapshot of `day`.

    Score and level come from morning_snapshot() (the wake-up row; null
    before there is a usable row). Acute load and the recovery clock come
    from the newest row, since every workout resets them. With several
    watches each one writes its own rows: when device_id (the primary
    training device) has rows for the day, only its rows are read,
    otherwise all rows. recoveryTime is the recovery clock at snapshot time;
    for today the hours elapsed since then are subtracted (floor 0).
    """
    out: Dict[str, Any] = {
        "readiness": None,
        "readiness_level": None,
        "readiness_at": None,
        "readiness_context": None,
        "readiness_latest": None,
        "recovery_hours": None,
        "recovery_hours_at": None,
        "acute_load": None,
    }
    snaps = readiness_snapshots(payload, day)
    if device_id is not None:
        own = [s for s in snaps if s.get("deviceId") is not None and str(s.get("deviceId")) == device_id]
        snaps = own or snaps
    if not snaps:
        return out
    morning = morning_snapshot(snaps)
    newest = snaps[0]
    if morning is not None:
        out["readiness"] = _nonneg_int(morning.get("score"))
        out["readiness_level"] = _status_code(morning.get("level"))
        out["readiness_at"] = _snapshot_clock(morning, zone)
        out["readiness_context"] = READINESS_CONTEXTS.get(scalar(morning.get("inputContext")))
        latest = _nonneg_int(newest.get("score"))
        if newest is not morning and latest != out["readiness"]:
            out["readiness_latest"] = latest
    out["acute_load"] = _nonneg_int(newest.get("acuteLoad"))
    # recoveryTimeChangePhrase says how the clock changed at this snapshot.
    # On a post-exercise row REACHED_ZERO means the clock had run out BEFORE
    # the workout, and recoveryTime is the NEW recovery (seen on live rows:
    # many hours right after a workout that followed a wake-up row with about
    # a minute left, counting down at the later rows). Upstream's helper
    # reads REACHED_ZERO as 0, which is right for the other rows only.
    phrase = newest.get("recoveryTimeChangePhrase")
    if newest.get("inputContext") == POST_EXERCISE_CONTEXT:
        phrase = None
    hours = _hours_from_recovery_minutes(newest.get("recoveryTime"), phrase)
    if hours is not None and is_today and hours > 0:
        taken = snapshot_time(newest, zone)
        if taken is not None:
            # In UTC: two datetimes of one ZoneInfo subtract as wall clocks, an hour off across a DST change
            # (a row with only timestampLocal is in the report's zone, as `now` is).
            elapsed = (now.astimezone(dt.timezone.utc) - taken.astimezone(dt.timezone.utc)).total_seconds() / 3600
            if elapsed > 0:
                hours = max(0.0, hours - elapsed)
    out["recovery_hours"] = round(float(hours), 1) if hours is not None else None
    if hours is not None:
        out["recovery_hours_at"] = _snapshot_clock(newest, zone)
    return out


def pick_training_device(latest: Any) -> Dict[str, Any]:
    """The record upstream's training._select_training_device picks without a device list.

    That is the record marked primaryTrainingDevice, else the first non-empty
    one. Upstream can also match the primary tracker from get_devices(); this
    report skips that extra Garmin call (with one watch both pick the same).
    """
    entries = [v for v in latest.values() if isinstance(v, dict) and v] if isinstance(latest, dict) else []
    for record in entries:
        if record.get("primaryTrainingDevice") is True:
            return record
    return entries[0] if entries else {}


def extract_load(payload: Any) -> Dict[str, Any]:
    latest = sc.dig(payload, "mostRecentTrainingStatus", "latestTrainingStatusData")
    record = pick_training_device(latest)
    dto = record.get("acuteTrainingLoadDTO")
    d = dto if isinstance(dto, dict) else {}
    return {
        "acute": _nonneg_int(d.get("dailyTrainingLoadAcute")),
        "chronic": _nonneg_int(d.get("dailyTrainingLoadChronic")),
        "acwr": sc.acwr_ratio(
            d.get("dailyTrainingLoadAcute"), d.get("dailyTrainingLoadChronic"), d.get("dailyAcuteChronicWorkloadRatio")
        ),
        "acwr_status": _status_code(d.get("acwrStatus")),
        "acwr_percent": _nonneg_int(d.get("acwrPercent")),
    }


# One finished activity's fields: (our name, Garmin's, the reader, the most one activity can have). Past the most the
# number is absurd and counts as none: 31 days, 20,000 km, 300 bpm, a load of 10,000, a training effect of 10 (its scale
# ends at 5).
_SESSION_FIELDS: Tuple[Tuple[str, str, Callable[[Any], Optional[float]], float], ...] = (
    ("minutes", "duration", _minutes, 31 * 24 * 60),
    ("km", "distance", _km, 20_000),
    ("avg_hr", "averageHR", _pos_int, 300),
    ("max_hr", "maxHR", _pos_int, 300),
    ("load", "activityTrainingLoad", _nonneg_int, 10_000),
    ("aerobic_te", "aerobicTrainingEffect", _effect, 10),
    ("anaerobic_te", "anaerobicTrainingEffect", _effect, 10),
)


def _session_values(activity: Dict[str, Any]) -> Dict[str, Optional[float]]:
    out = {}
    for name, field, read, most in _SESSION_FIELDS:
        value = read(activity.get(field))
        out[name] = value if value is not None and value <= most else None
    return out


def _by_start(payload: Sequence[Any]) -> List[Dict[str, Any]]:
    """The activities, oldest first; one listed twice (a repeated page) once, as the weekly status and compare_periods
    count it."""
    seen: Set[Any] = set()
    out = []
    for item in payload:
        aid = gl.list_id(item.get("activityId")) if isinstance(item, dict) else None
        if not isinstance(item, dict) or aid in seen:
            continue
        if aid is not None:
            seen.add(aid)
        out.append(item)
    return sorted(out, key=lambda x: str(x.get("startTimeLocal") or ""))


def _sent_nothing(value: Any, read: Callable[[Any], Optional[float]]) -> bool:
    """True when Garmin sent no value: null, 0, an empty or blank text, or (for a heart rate, where Garmin sends a
    negative for "no value") a negative number."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return True
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return value == 0 or (read is _pos_int and value < 0)


def unread_sessions(payload: Any, path: str) -> List[str]:
    """`path`[i].<field> for every value of extract_sessions(payload) that Garmin sent and that is none here: another type
    than expected, or an absurd number. A field Garmin left out, null, 0 or an empty text is not named, nor is a negative
    heart rate: it has no value."""
    out = []
    for i, a in enumerate(_by_start(payload) if isinstance(payload, list) else []):
        values = _session_values(a)
        for name, field, read, _ in _SESSION_FIELDS:
            if values[name] is None and not _sent_nothing(a.get(field), read):
                out.append(f"{path}[{i}].{name}")
    return out


def extract_sessions(payload: Any, *, start: bool = False) -> Optional[List[Dict[str, Any]]]:
    """Completed activities from the activity-list search, oldest first.

    None when the fetch failed (unknown), [] when Garmin listed nothing.
    start=True adds "start_local", the local start time (HH:MM).
    """
    if payload is None:
        return None
    if not isinstance(payload, list):
        return []  # 204 No Content arrives as {}
    sessions = []
    for a in _by_start(payload):
        type_key = _text(sc.dig(a, "activityType", "typeKey"))
        session = {
            "sport": sc.sport_group(type_key),
            "type": type_key,
            "name": th.name_or_none(a.get("activityName")),
        }
        if start:
            started = sc.parse_garmin_time(a.get("startTimeLocal"))
            session["start_local"] = started.strftime("%H:%M") if started is not None else None
        session.update(_session_values(a))
        sessions.append(session)
    return sessions


def completion_activities(
    payload: Any, zone: Optional[ZoneInfo] = None, day: Optional[dt.date] = None
) -> List[Dict[str, Any]]:
    """A day's activities in status_common.match_completions' shape, in start order.

    The date comes from status_common.activity_times: startTimeLocal, else
    (day given, the local date the list was asked for) that day, else
    startTimeGMT read in zone. The activity ids only pair activities with
    workouts; they never reach the status. An activity listed twice counts once.
    """
    if not isinstance(payload, list):
        return []
    tz: dt.tzinfo = zone if zone is not None else dt.timezone.utc
    timed = [(sc.activity_times(a, tz, day), a) for a in _by_start(payload)]
    timed.sort(key=lambda t: (t[0][0] or dt.date.min, t[0][1] or dt.datetime.min))
    out = []
    for i, ((start_day, _), a) in enumerate(timed):
        activity_id = scalar(a.get("activityId"))
        out.append(
            {
                "date": start_day.isoformat() if start_day is not None else None,
                "sport": sc.completion_sport(sc.dig(a, "activityType", "typeKey")),
                # Without an id each activity still pairs with one workout only.
                "id": activity_id if activity_id is not None else f"#{i}",
                # Read only by the size rule (DONE_BY_SIZE=on, status_common.completion).
                "seconds": _first_positive(a.get("duration")),
                "meters": _first_positive(a.get("distance")),
            }
        )
    return out


def athlete_thresholds(lactate: Any, ftp: Any) -> Dict[str, Any]:
    """The athlete's thresholds the range rules compare with (None = unknown).

    lactate is garminconnect's get_lactate_threshold() payload (latest:
    {"speed_and_heart_rate": {...}, "power": {...}}), ftp is
    get_cycling_ftp()'s (a dict, or a list of them).
    """
    shr = sc.dig(lactate, "speed_and_heart_rate")
    shr = shr if isinstance(shr, dict) else {}
    records = ftp if isinstance(ftp, list) else [ftp]
    ftp_w = next(
        (w for w in (_pos_int(r.get("functionalThresholdPower")) for r in records if isinstance(r, dict)) if w), None
    )
    return {"lt_speed_mps": lt_speed_mps(shr.get("speed")), "lt_hr": _pos_int(shr.get("heartRate")), "ftp_w": ftp_w}


def thresholds_read(needed: Sequence[str], athlete: Optional[Dict[str, Any]]) -> List[str]:
    """The "thresholds_read" field (1.2.0 app test 9c): the thresholds_athlete keys this status read from Garmin,
    those a planned workout's range target needed and any other value the same read gave (the lactate-threshold
    read gives both its values). A null listed here is one Garmin did not give (it is in `missing`); a key not
    listed was not needed today and its null says nothing about Garmin."""
    a = athlete or {}
    return [field for key, field in ATHLETE_FIELDS if key in needed or a.get(key) is not None]


def athlete_out(athlete: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The "thresholds_athlete" field: no ids, pace as m:ss per km."""
    a = athlete or {}
    return {"lt_pace_min_km": pace_min_km(a.get("lt_speed_mps")), "lt_hr": a.get("lt_hr"), "ftp_w": a.get("ftp_w")}
