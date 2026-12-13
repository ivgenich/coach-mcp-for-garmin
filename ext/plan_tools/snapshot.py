"""Garmin to Snapshot: fetch_snapshot and the reads it makes (history, loads, course, calendar)."""

from __future__ import annotations

import dataclasses
import datetime as dt
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import course_profile
import daily_status as ds
import plan_engine as pe
import plan_store as ps
import status_common as sc

from plan_tools.texts import ACTIVITY_LIMIT, HISTORY_WEEKS, log, MAX_PLAN_DAYS, OWN_PREFIX, WINDOW_DAYS
from plan_tools.parse import _DATE_RE
from plan_tools.inputs import _activity_day, swim_activities


# --- Garmin -> Snapshot ---------------------------------------------------------------------------------------

COURSE_PATH = "/course-service/course/{}"


def load_call_name(days_ago: int) -> str:
    return "training_status" if days_ago == 0 else f"training_status_{days_ago}d"


HR_ZONES_PATH = "/biometric-service/heartRateZones"  # upstream's get_heart_rate_zones reads this one


def snapshot_calls(
    client: Any, today: dt.date, race_date: dt.date, course_id: Optional[int] = None, sports: Sequence[str] = ("run",)
) -> Dict[str, sc.Call]:
    first = pe.monday(today) - dt.timedelta(days=7 * HISTORY_WEEKS)
    end = min(race_date + dt.timedelta(days=1), today + dt.timedelta(days=MAX_PLAN_DAYS))
    calls = {
        "stats": sc.call(sc.client_method(client, "get_stats"), today.isoformat()),
        "activities": sc.call(
            sc.activities_call(client),
            params={
                "startDate": first.isoformat(),
                "endDate": today.isoformat(),
                "start": "0",
                "limit": str(ACTIVITY_LIMIT),
            },
        ),
        "lactate_threshold": sc.call(sc.client_method(client, "get_lactate_threshold")),
        "race_predictions": sc.call(sc.client_method(client, "get_race_predictions")),
        "max_metrics": sc.call(sc.client_method(client, "get_max_metrics"), today.isoformat()),
        "schedule": sc.call(
            sc.client_method(client, "query_garmin_graphql"), ds.schedule_query(today.isoformat(), end.isoformat())
        ),
    }
    # Garmin's acute/chronic load on the check days (the planned-load model is compared with it)
    for back in pe.RULES["acwr"]["check_days_ago"]:
        day = today - dt.timedelta(days=int(back))
        calls[load_call_name(int(back))] = sc.call(sc.client_method(client, "get_training_status"), day.isoformat())
    if course_id is not None:  # only when asked: one course read for the race pacing
        calls["course"] = sc.call(sc.client_method(client, "connectapi"), COURSE_PATH.format(int(course_id)))
    if "bike" in sports:  # v4: only for a plan that schedules rides: the cycling FTP and heart-rate zones
        calls["cycling_ftp"] = sc.call(sc.client_method(client, "get_cycling_ftp"))
        calls["hr_zones"] = sc.call(sc.client_method(client, "connectapi"), HR_ZONES_PATH)
    return calls


def run_history(activities: Any, today: dt.date) -> Tuple[Tuple[pe.Meters, ...], Tuple[int, ...], Optional[pe.Meters]]:
    """(km per full week oldest first, runs per week, longest run) of the HISTORY_WEEKS weeks before this one."""
    week_m, runs, longest = sport_history(activities, today, "run")
    return (tuple(pe.Meters(m) for m in week_m), runs, pe.Meters(longest) if longest is not None else None)


# v4: each sport's history volume: (activity field, unit, the most one activity may count)
_HISTORY_VOLUME = {"run": ("distance", 200_000.0), "bike": ("duration", 86_400.0), "swim": ("distance", 20_000.0)}


def sport_history(
    activities: Any, today: dt.date, sport: str
) -> Tuple[Tuple[float, ...], Tuple[int, ...], Optional[float]]:
    """(volume per full week oldest first, activities per week, the biggest one) of `sport` (status_common's
    sport group: indoor and virtual rides are rides) in the HISTORY_WEEKS weeks before this one, in the sport's
    unit (plan_sports: metres for a run or swim, seconds for a ride)."""
    field, most = _HISTORY_VOLUME[sport]
    first = pe.monday(today) - dt.timedelta(days=7 * HISTORY_WEEKS)
    week = [0.0] * HISTORY_WEEKS
    count = [0] * HISTORY_WEEKS
    biggest = 0.0
    for a in activities if isinstance(activities, list) else []:
        if not isinstance(a, dict) or sc.sport_group(sc.dig(a, "activityType", "typeKey")) != sport:
            continue
        day = _activity_day(a)
        value = sc.num(a.get(field))
        if day is None or value is None or value <= 0 or value > most:
            continue
        if first <= day < today:
            biggest = max(biggest, float(value))
        index = (day - first).days // 7
        if 0 <= index < HISTORY_WEEKS:
            week[index] += float(value)
            count[index] += 1
    return tuple(week), tuple(count), biggest if biggest > 0 else None


def bike_thresholds(lactate: Any, ftp: Any, zones: Any) -> Tuple[Optional[int], Optional[int], bool]:
    """(cycling FTP W, cycling threshold heart rate bpm, cycling heart-rate zones set) from get_cycling_ftp
    (daily_status.athlete_thresholds), else the lactate-threshold payload's power record when it is a cycling
    one (a running power FTP never counts); the threshold heart rate from heartRateCycling, else the CYCLING
    entry of the heart-rate zones."""
    ftp_w = ds.athlete_thresholds(lactate, ftp).get("ftp_w")
    if not ftp_w:
        power = sc.dig(lactate, "power")
        if isinstance(power, dict) and str(power.get("sport") or "").upper() == "CYCLING":
            ftp_w = ds.athlete_thresholds(None, power).get("ftp_w")
    ftp_w = int(ftp_w) if ftp_w and 50 <= ftp_w <= 700 else None
    lthr = sc.num(sc.dig(lactate, "speed_and_heart_rate", "heartRateCycling"))
    cycling = (
        next((z for z in zones if isinstance(z, dict) and z.get("sport") == "CYCLING"), None)
        if isinstance(zones, list)
        else None
    )
    if not lthr and cycling is not None:
        lthr = sc.num(cycling.get("lactateThresholdHeartRateUsed"))
    lthr_bpm = int(lthr) if lthr and 80 <= lthr <= 220 else None
    return ftp_w, lthr_bpm, cycling is not None


def activity_loads(activities: Any, today: dt.date) -> Tuple[pe.ActivityLoad, ...]:
    """Every sport's activities of the history weeks up to today with a duration and Garmin's training load
    (activityTrainingLoad): day, sport group, seconds, load, metres. Names are never read."""
    first = pe.monday(today) - dt.timedelta(days=7 * HISTORY_WEEKS)
    out = []
    for a in activities if isinstance(activities, list) else []:
        if not isinstance(a, dict):
            continue
        day = _activity_day(a)
        secs = sc.num(a.get("duration"))
        load = sc.num(a.get("activityTrainingLoad"))
        if (
            day is None
            or not first <= day <= today
            or secs is None
            or not 0 < secs <= 86400
            or load is None
            or not 0 <= load <= 2000
        ):
            continue
        meters = sc.num(a.get("distance"))
        out.append(
            pe.ActivityLoad(
                day,
                sc.sport_group(sc.dig(a, "activityType", "typeKey")),
                pe.Seconds(float(secs)),
                float(load),
                pe.Meters(float(meters) if meters and 0 < meters <= 500_000 else 0.0),
            )
        )
    return tuple(sorted(out, key=lambda x: (x.date, x.sport, x.seconds, x.load)))


def garmin_loads(data: Mapping[str, Any], today: dt.date) -> Tuple[pe.GarminLoad, ...]:
    """Garmin's acute and chronic load on each check day (the record daily_status reads), when both are there."""
    out = []
    for back in pe.RULES["acwr"]["check_days_ago"]:
        load = ds.extract_load(data.get(load_call_name(int(back))))
        if load.get("acute") is not None and load.get("chronic"):
            out.append(
                pe.GarminLoad(today - dt.timedelta(days=int(back)), float(load["acute"]), float(load["chronic"]))
            )
    return tuple(out)


def course_of(payload: Any) -> Optional[pe.Course]:
    """The course's length and climbs from course_profile.analyze_course (numbers only), or None."""
    if not isinstance(payload, dict) or not payload.get("geoPoints"):
        return None
    try:
        result = course_profile.analyze_course(payload, include_profile=False)
    except (ValueError, TypeError, KeyError, ZeroDivisionError):  # sc.NoData is a ValueError
        return None
    climbs = []
    for c in result.get("climbs") or []:
        start, end, gain = sc.num(c.get("start_km")), sc.num(c.get("end_km")), sc.num(c.get("elevation_gain_m"))
        if start is not None and end is not None and gain is not None and end > start:
            climbs.append(pe.Climb(pe.Meters(start * 1000.0), pe.Meters(end * 1000.0), pe.Meters(gain)))
    distance = sc.num(result.get("distance_m"))
    return pe.Course(pe.Meters(float(distance)), tuple(climbs)) if distance and distance > 0 else None


def predictions(payload: Any) -> Tuple[Tuple[str, int], ...]:
    rec = payload[-1] if isinstance(payload, list) and payload else payload
    if not isinstance(rec, dict):
        return ()
    out = []
    # (name, key, plausible seconds): the 5K and 10K anchor the interval and threshold bands
    for name, key, lo, hi in (
        ("marathon", "timeMarathon", 3600, 12 * 3600),
        ("half", "timeHalfMarathon", 3600, 12 * 3600),
        ("5k", "time5K", 600, 3 * 3600),
        ("10k", "time10K", 1200, 6 * 3600),
    ):
        v = sc.num(rec.get(key))
        if v is not None and lo <= v <= hi:
            out.append((name, int(v)))
    return tuple(out)


def vo2max(payload: Any, training_status: Any = None) -> Optional[float]:
    """The running VO2max: get_max_metrics' record of today (Garmin answers [] on a day without a new
    reading), else the training status' mostRecentVO2Max.generic (the last reading, as get_weekly_status
    reads it)."""
    items = payload if isinstance(payload, list) else [payload]
    items = items + [sc.dig(training_status, "mostRecentVO2Max")]
    for item in items:
        v = sc.num(sc.dig(item, "generic", "vo2MaxPreciseValue")) or sc.num(sc.dig(item, "generic", "vo2MaxValue"))
        if v is not None and 10 <= v <= 100:
            return round(v, 1)
    return None


def fixed_sessions(
    entries: Optional[List[Dict[str, Any]]],
    athlete: Mapping[str, Any],
    own_ids: Optional[Set[int]] = None,
    details: Optional[Mapping[int, Optional[Dict[str, Any]]]] = None,
) -> Tuple[pe.FixedSession, ...]:
    """The calendar's workouts that are not the plan's own, as daily_status classifies them (hard or long). Ours:
    the workout ids in `own_ids` (the plan store's Garmin workout ids), so the user's own session named "Coach ..."
    still counts; only when the store could not be read (own_ids None), a workout named "Coach ..." is taken as
    ours. details (calendar_details): entry index -> upstream's curated workout (None: not read), the steps
    classify_workout judges hard by, as get_daily_status does (1.2.0 app test 1.5: without them a structured
    workout was hard by its name alone, so the two tools disagreed about the same workout). km: the workout's
    estimated distance (None: unknown); basis: "steps" when the steps decided hard, else "name"."""
    out = []
    for i, e in enumerate(entries or []):
        if _own_entry(e, own_ids):
            continue
        day = _entry_day(e)
        if day is None:
            continue
        cur = details.get(i) if details is not None else None
        c = ds.classify_workout(e, cur, athlete=dict(athlete))
        sport = c.get("sport") if c.get("sport") in ("run", "bike", "swim") else "other"
        minutes = sc.num(c.get("minutes"))
        dist = sc.num(c.get("km"))
        out.append(
            pe.FixedSession(
                date=day,
                sport=str(sport),
                hard=bool(c.get("hard")),
                long=bool(c.get("long")),
                minutes=float(minutes) if minutes and 0 < minutes <= 1440 else None,
                km=float(dist) if dist and 0 < dist <= 1000 else None,
                basis="steps" if c.get("structured") else "name",
            )
        )
    return tuple(sorted(out, key=lambda f: (f.date, f.sport)))


def _own_entry(e: Mapping[str, Any], own_ids: Optional[Set[int]]) -> bool:
    """A calendar entry that is the plan's own workout (fixed_sessions)."""
    name = e.get("workoutName")
    if own_ids is not None:
        return _garmin_id(e.get("workoutId")) in own_ids
    return isinstance(name, str) and name.startswith(OWN_PREFIX)


def _entry_day(e: Mapping[str, Any]) -> Optional[dt.date]:
    day_text = str(e.get("scheduleDate") or "")[:10]
    if not _DATE_RE.fullmatch(day_text):
        return None
    try:
        return dt.date.fromisoformat(day_text)
    except ValueError:
        return None


# 1.2.0 app test (1.5, item 1): the calendar's workouts of the plan's first CALENDAR_DETAIL_DAYS days (the days the
# answer's calendar field shows, which weeks 0 and 1 depend on) are read with their steps, at most
# MAX_CALENDAR_DETAILS workouts (one read per workout), so hard means the same as in get_daily_status. Later ones and
# any that could not be read are judged by name and estimate, as get_daily_status judges an unreadable workout.
CALENDAR_DETAIL_DAYS = 2 * WINDOW_DAYS
MAX_CALENDAR_DETAILS = 14


async def calendar_details(
    client: Any, entries: Optional[List[Dict[str, Any]]], today: dt.date, own_ids: Optional[Set[int]], deadline_s: float
) -> Dict[int, Optional[Dict[str, Any]]]:
    """Entry index -> upstream's curated workout (daily_status's curate step) for the calendar entries of the next
    CALENDAR_DETAIL_DAYS days that are not the plan's own, at most MAX_CALENDAR_DETAILS reads (the same workout twice:
    one read), within deadline_s. Nothing without upstream's curate helper (unit tests without garmin_mcp)."""
    curate = ds._upstream("workouts", "_curate_workout_details")
    if curate is None or not entries:
        return {}
    last = today + dt.timedelta(days=CALENDAR_DETAIL_DAYS - 1)
    calls: Dict[str, sc.Call] = {}
    source_of: Dict[int, str] = {}
    by_key: Dict[Any, str] = {}
    for i, e in enumerate(entries):
        day = _entry_day(e)
        if day is None or not today <= day <= last or _own_entry(e, own_ids):
            continue
        key = e.get("workoutId") or e.get("workoutUuid")
        if key is not None and key in by_key:
            source_of[i] = by_key[key]
            continue
        if len(calls) >= MAX_CALENDAR_DETAILS:
            continue
        spec = ds._workout_call(client, e)
        if spec is None:
            continue
        name = f"calendar_workout_{len(calls) + 1}"
        calls[name] = spec
        source_of[i] = name
        if key is not None:
            by_key[key] = name
    if not calls:
        return {}
    results = await sc.fetch_all(calls, deadline_s=max(0.0, deadline_s))
    curated: Dict[str, Optional[Dict[str, Any]]] = {}
    for name, res in results.items():
        raw = sc.data_of(res) if res.get("ok") else None
        try:
            curated[name] = curate(raw) if isinstance(raw, dict) and raw else None
        except Exception:  # noqa: BLE001 - an unreadable workout is judged by its name, as in daily_status
            curated[name] = None
    return {i: curated.get(name) for i, name in source_of.items()}


def _garmin_id(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if 0 < n <= ps.MAX_GARMIN_ID else None


def own_workout_ids(get_store: Callable[[], ps.PlanStore]) -> Optional[Set[int]]:
    """The Garmin workout ids this install wrote (plan_workouts, every plan), or None when the store cannot be
    read (fixed_sessions then falls back to the name)."""
    try:
        return {int(r["garmin_workout_id"]) for r in get_store().all_write_rows() if r.get("garmin_workout_id")}
    except Exception as exc:  # noqa: BLE001 - a store without the tables, or down: the name fallback
        log.info("plans: the plan's own workout ids were not read (%s)", type(exc).__name__)
        return None


async def fetch_snapshot(
    client: Any,
    today: dt.date,
    race_date: dt.date,
    course_id: Optional[int] = None,
    own_ids: Optional[Set[int]] = None,
    sports: Sequence[str] = ("run",),
) -> Tuple[pe.Snapshot, Optional[str], List[str]]:
    """(Snapshot, Garmin profile id or None, the sources that failed). Raises sc.SystemicFailure when the first
    call failed for every call alike (login, rate limit, Garmin down). The course is read only with a
    course_id; the cycling FTP and heart-rate zones only for a plan that schedules rides (`sports`)."""
    started = time.monotonic()
    results = await sc.fetch_all(snapshot_calls(client, today, race_date, course_id, sports), first="stats")
    reason = sc.systemic_failure(results, "stats")
    if reason:
        raise sc.SystemicFailure(reason)
    failed = sorted(name for name, r in results.items() if not r.get("ok"))
    data = {name: sc.data_of(r) for name, r in results.items()}
    week_m, runs, longest = run_history(data.get("activities"), today)
    athlete = ds.athlete_thresholds(data.get("lactate_threshold"), None)
    entries = ds.schedule_entries(data.get("schedule"))
    if entries is None and "schedule" not in failed:
        failed.append("schedule")
    details = await calendar_details(
        client, entries, today, own_ids, sc.DEFAULT_DEADLINE_S - (time.monotonic() - started)
    )
    # the thresholds the calendar workouts' range targets need, as get_daily_status reads them: the cycling FTP
    # too when a ride's power target needs it (a plan without rides does not read it otherwise)
    needed = (
        ds.thresholds_needed([(ds.workout_sport(entries[i], c), c) for i, c in details.items() if c is not None])
        if entries
        else []
    )
    ftp_payload = data.get("cycling_ftp")
    if "ftp_w" in needed and "cycling_ftp" not in data:
        more = await sc.fetch_all(
            {"cycling_ftp": sc.call(sc.client_method(client, "get_cycling_ftp"))},
            deadline_s=max(0.0, sc.DEFAULT_DEADLINE_S - (time.monotonic() - started)),
        )
        ftp_payload = sc.data_of(more.get("cycling_ftp")) if more.get("cycling_ftp", {}).get("ok") else None
    cal_athlete = ds.athlete_thresholds(data.get("lactate_threshold"), ftp_payload)
    course = course_of(data.get("course")) if course_id is not None else None
    if course_id is not None and course is None and "course" not in failed:
        failed.append("course")
    garmin = garmin_loads(data, today)
    now = next((g for g in garmin if g.date == today), None)
    snap = pe.Snapshot(
        today=today,
        week_m=week_m,
        week_runs=runs,
        longest_run_8w_m=longest,
        lt_speed_mps=pe.MetersPerSecond(athlete["lt_speed_mps"]) if athlete.get("lt_speed_mps") else None,
        vo2max=vo2max(data.get("max_metrics"), data.get(load_call_name(0))),
        prediction_s=predictions(data.get("race_predictions")),
        fixed=fixed_sessions(entries, cal_athlete, own_ids, details),
        activity_load=activity_loads(data.get("activities"), today),
        garmin_load=garmin,
        course=course,
        swims=swim_activities(data.get("activities"), today),
        acwr=round(now.acute / now.chronic, 2) if now is not None and now.chronic > 0 else None,
    )
    if "bike" in sports:
        bike_s, rides, longest_ride = sport_history(data.get("activities"), today, "bike")
        ftp_w, lthr, zones = bike_thresholds(
            data.get("lactate_threshold"), data.get("cycling_ftp"), data.get("hr_zones")
        )
        snap = dataclasses.replace(
            snap,
            bike_week_s=tuple(pe.Seconds(x) for x in bike_s),
            bike_week_rides=rides,
            longest_ride_8w_s=pe.Seconds(longest_ride) if longest_ride else None,
            ftp_w=ftp_w,
            bike_lthr=lthr,
            bike_hr_zones=zones,
        )
    pid = sc.dig(data.get("stats"), "userProfileId")
    profile = (
        str(pid).strip() if isinstance(pid, (int, str)) and not isinstance(pid, bool) and str(pid).strip() else None
    )
    return snap, profile, sorted(failed)
