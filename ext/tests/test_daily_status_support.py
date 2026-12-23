"""Shared by the test_daily_status*.py modules: the synthetic day, the fake Garmin client, the workout builders and
the stand-ins for the plan and check-in stores. No test here."""

from __future__ import annotations

import asyncio
import copy
import datetime as dt
import importlib.metadata
import importlib.util
import json
import logging
import os
import re
import threading
import time
from zoneinfo import ZoneInfo

import mcp2_compat

# On mcp 2.x, serve garmin_mcp's `from mcp.server.fastmcp import FastMCP` from
# the adapter, as the image's .pth file does; a no-op on mcp 1.x.
mcp2_compat.register_finder()

import daily_status as ds
import status_common as sc

STATUS_LOG = logging.getLogger("garmin_ext.status")
_saved_log = None


def setUpModule():
    # Imported once here: mock.patch.dict("sys.modules", ...) drops what is imported inside it, and each status would
    # import upstream again (half a second).
    for module in ("workouts", "health_wellness", "training"):
        ds._upstream(module, "selfcheck")
    # fetch_all logs every failed source. Keep the test output clean; assertLogs still sees them.
    global _saved_log
    _saved_log = (STATUS_LOG.handlers[:], STATUS_LOG.propagate)
    STATUS_LOG.handlers, STATUS_LOG.propagate = [logging.NullHandler()], False


def tearDownModule():
    STATUS_LOG.handlers, STATUS_LOG.propagate = _saved_log


HAVE_UPSTREAM = importlib.util.find_spec("garmin_mcp") is not None
NEEDS_UPSTREAM = "needs upstream garmin_mcp (workout curation)"

# Tests set their own zone: REPORT_TZ is required and has no default.
TZ_NAME = "Europe/Athens"
TZ = ZoneInfo(TZ_NAME)
DAY = "2026-03-18"  # a Wednesday; Athens is on UTC+2 that week
PREV, PREV2, NEXT = "2026-03-17", "2026-03-16", "2026-03-19"
NOW = dt.datetime(2026, 3, 18, 6, 30, tzinfo=TZ)
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "daily_status")

# Synthetic workout ids the fake calendar points at (fixture files carry no ids).
EASY_ID, THRESHOLD_ID, SWIM_ID = 7770001, 7770002, 7770003
RANGE_RUN_ID, RANGE_RIDE_ID = 7770004, 7770005
# Synthetic athlete thresholds (the lactate_threshold and cycling_ftp fixtures).
ATHLETE = {"lt_speed_mps": 3.7, "lt_hr": 172, "ftp_w": 240}


class GarminConnectConnectionError(Exception):
    """Same name and module as garminconnect's; upstream's proxy re-raises it with a hint appended.

    The module matters: the tool-error table reads only Garmin, network and timeout errors."""

    __module__ = "garminconnect.exceptions"


class GarminConnectTooManyRequestsError(Exception):
    __module__ = "garminconnect.exceptions"


def fixture(name):
    with open(os.path.join(FIXTURES, name + ".json"), encoding="utf-8") as fh:
        return json.load(fh)


def run(coro):
    return asyncio.run(coro)


# --- rule-level helpers -------------------------------------------------------


def recovery(**kw):
    base = {
        "sleep_hours": 7.5,
        "sleep_hours_prev": 7.5,
        "hrv": 60,
        "hrv_7d": 60,
        "hrv_range": {"low_upper": 44, "balanced_low": 50, "balanced_upper": 70},
        "rhr": 48,
        "rhr_7d": 48,
        "readiness": 70,
        "recovery_hours": 2.0,
    }
    base.update(kw)
    return base


def load(**kw):
    base = {"acwr": 1.0, "acwr_status": "OPTIMAL"}
    base.update(kw)
    return base


EASY = {"class": "easy"}
HARD = {"class": "hard_or_long"}
DONE_EASY = {"class": "easy", "completed": True}
DONE_HARD = {"class": "hard_or_long", "completed": True}
OK_TREND = [(60, 50), (60, 50), (60, 50)]


def flag(flag_id):
    return {"id": flag_id, "level": ds.FLAG_LEVELS[flag_id], "label_en": ds.flag_label(flag_id)}


# --- workout helpers (upstream's curated shape) -------------------------------


def step(
    kind,
    end="time",
    value=600.0,
    target=None,
    zone=None,
    low=None,
    high=None,
    sec=None,
    sec_zone=None,
    sec_low=None,
    sec_high=None,
    unit=None,
):
    s = {"type": kind, "end_condition": end}
    if value is not None:
        s["end_condition_value"] = value
    for prefix, t, z, lo, hi in (("", target, zone, low, high), ("secondary_", sec, sec_zone, sec_low, sec_high)):
        if t:
            s[f"{prefix}target_type"] = t
            if lo is not None:
                s[f"{prefix}target_value_low"] = lo
            if hi is not None:
                s[f"{prefix}target_value_high"] = hi
            if z is not None:
                s[f"{prefix}target_zone"] = z
    if unit:
        s["target_value_unit"] = unit
    return s


def repeat(count, *steps):
    return {
        "type": "repeat",
        "end_condition": "iterations",
        "end_condition_value": float(count),
        "repeat_count": count,
        "steps": list(steps),
        "step_count": len(steps),
    }


def curated(*steps, sport="running", secs=None, meters=None):
    w = {"name": "w", "sport": sport, "segments": [{"order": 1, "sport": sport, "steps": list(steps)}]}
    if secs:
        w["estimated_duration_seconds"] = secs
    if meters:
        w["estimated_distance_meters"] = meters
    return w


def entry(name="Workout", sport="running", secs=None, meters=None, date=DAY, **kw):
    e = {
        "scheduleDate": date,
        "workoutName": name,
        "workoutType": sport,
        "estimatedDurationInSecs": secs,
        "estimatedDistanceInMeters": meters,
        "associatedActivityId": None,
    }
    e.update(kw)
    return e


# --- fake Garmin client -------------------------------------------------------


def schedule_with_ids():
    data = fixture("schedule")
    items = data["data"]["workoutScheduleSummariesScalar"]
    for item, workout_id in zip(items, (EASY_ID, THRESHOLD_ID, SWIM_ID)):
        item["workoutId"] = workout_id
    return data


def default_data():
    return {
        f"stats:{DAY}": fixture("stats"),
        f"sleep:{DAY}": fixture("sleep_night"),
        f"sleep:{PREV}": fixture("sleep_prev_night"),
        f"readiness:{DAY}": fixture("readiness"),
        f"hrv:{DAY}": fixture("hrv_d0"),
        f"hrv:{PREV}": fixture("hrv_d1"),
        f"hrv:{PREV2}": fixture("hrv_d2"),
        f"training_status:{DAY}": fixture("training_status"),
        "schedule": schedule_with_ids(),
        f"activities:{PREV}": fixture("activities_prev"),
        f"workout:{EASY_ID}": fixture("workout_easy_run"),
        f"workout:{THRESHOLD_ID}": fixture("workout_threshold_run"),
        f"workout:{SWIM_ID}": fixture("workout_technique_swim"),
        f"workout:{RANGE_RUN_ID}": fixture("workout_pace_range_run"),
        f"workout:{RANGE_RIDE_ID}": fixture("workout_power_range_ride"),
        "lactate_threshold": fixture("lactate_threshold"),
        "cycling_ftp": fixture("cycling_ftp"),
    }


def range_schedule():
    """Today a single-step pace-range run, tomorrow a ride with power ranges in a repeat."""
    return {
        "data": {
            "workoutScheduleSummariesScalar": [
                entry("Aerobic pace run", secs=3000, meters=9000.0, workoutId=RANGE_RUN_ID),
                entry("Threshold 4x8", "cycling", secs=4080, date=NEXT, workoutId=RANGE_RIDE_ID),
            ]
        }
    }


def with_activity_ids(activities, first=8880001):
    for i, activity in enumerate(activities):
        activity["activityId"] = first + i
    return activities


class FakeClient:
    """Synchronous stand-in for upstream's Garmin proxy, serving fixtures."""

    garmin_connect_activities = "/activitylist-service/activities/search/activities"

    def __init__(self, data=None, fail=None, slow=None):
        self.data = default_data() if data is None else data
        self.fail = fail or {}
        self.slow = slow or {}
        self.calls = []
        self.queries = []
        self._lock = threading.Lock()

    def _serve(self, key, empty):
        with self._lock:
            self.calls.append(key)
        if key in self.slow:
            time.sleep(self.slow[key])
        if key in self.fail:
            raise self.fail[key]
        return copy.deepcopy(self.data.get(key, empty))

    def get_stats(self, d):
        return self._serve(f"stats:{d}", {})

    def get_sleep_data(self, d):
        return self._serve(f"sleep:{d}", {})

    def get_training_readiness(self, d):
        return self._serve(f"readiness:{d}", [])

    def get_hrv_data(self, d):
        return self._serve(f"hrv:{d}", {})

    def get_training_status(self, d):
        return self._serve(f"training_status:{d}", {})

    def query_garmin_graphql(self, query):
        self.queries.append(query)
        return self._serve("schedule", {"data": {"workoutScheduleSummariesScalar": []}})

    def get_workout_by_id(self, workout_id):
        return self._serve(f"workout:{workout_id}", {})

    def get_lactate_threshold(self, *, latest=True, start_date=None, end_date=None, aggregation="daily"):
        assert latest is True and start_date is None
        return self._serve("lactate_threshold", {})

    def get_cycling_ftp(self):
        return self._serve("cycling_ftp", {})

    def connectapi(self, path, params=None):
        if path == self.garmin_connect_activities:
            assert params["startDate"] == params["endDate"], params
            return self._serve(f"activities:{params['startDate']}", [])
        prefix = "workout-service/fbt-adaptive/"
        if path.startswith(prefix):
            return self._serve(f"workout:{path[len(prefix) :]}", {})
        raise AssertionError(f"unexpected path {path}")


def build(client=None, **kw):
    kw.setdefault("tz", TZ_NAME)
    kw.setdefault("now", NOW)
    return run(ds.build_daily_status(client or FakeClient(), kw.pop("date", ""), **kw))


# --- extraction ---------------------------------------------------------------


def snapshot(ts, minutes, score=52, phrase=None, date=DAY):
    return {
        "calendarDate": date,
        "timestampLocal": ts,
        "score": score,
        "level": "MODERATE",
        "recoveryTime": minutes,
        "recoveryTimeChangePhrase": phrase,
        "acuteLoad": 600,
    }


def row(ts, context, minutes=300, score=52, sleep_score=74, phrase=None):
    """A readiness row with Garmin's inputContext; sleep_score=None = not scored yet."""
    out = dict(snapshot(ts, minutes, score=score, phrase=phrase), inputContext=context)
    if sleep_score is not None:
        out["sleepScore"] = sleep_score
    return out


PRE_SLEEP = row("2026-03-18T00:13:00.0", ds.REALTIME_CONTEXT, minutes=0, score=41, sleep_score=None)
WAKE = row("2026-03-18T06:10:00.0", ds.WAKEUP_CONTEXT, minutes=240, score=63)


# --- text ---------------------------------------------------------------------


def planned(name, sport="running", secs=1800, meters=None, hard_zone=None, date=DAY):
    steps = [step("interval", target="heart.rate.zone", zone=hard_zone or 2)]
    return ds.classify_workout(entry(name, sport, secs, meters, date=date), curated(*steps, sport=sport))


HEBREW = re.compile("[\u0590-\u05ff]")
# Hebrew workout names for the right-to-left tests, written as escapes so the
# file holds no Hebrew letters: "run", "swim", "ride".
RTL_RUN = "\u05e8\u05d9\u05e6\u05d4"


# --- public API ---------------------------------------------------------------

# The status fields and RULES_VERSION are public API. These key sets were recorded from the code with this
# file's FakeClient (both interpreters gave the same sets); a change to them is a change to the public API.
DAILY_KEYS = frozenset(
    {
        "kind",
        "rules_version",
        "date",
        "weekday_en",
        "generated_at",
        "tz",
        "level",
        "level_en",
        "level_reason",
        "recommendation",
        "recommendation_en",
        "recovery",
        "load",
        "today",
        "today_done",
        "tomorrow",
        "flags",
        "in_range",
        "explain",
        "rules_checked",
        "missing",
        "thresholds",
        "thresholds_athlete",
        "thresholds_read",
        "sources",
    }
)


class KeyModeClient(FakeClient):
    """FakeClient whose methods Garmin's Personal API lacks fail the test if called."""

    def _not_in_key_mode(self, *args, **kwargs):
        raise AssertionError("key mode called a skipped source")

    get_training_readiness = get_training_status = query_garmin_graphql = _not_in_key_mode
    get_workout_by_id = get_lactate_threshold = get_cycling_ftp = _not_in_key_mode


# --- training plan (PLAN_TRACKING=on) -------------------------------------------

PROFILE = 71000001
SESSION = {
    "workout_key": "wk-1",
    "date": DAY,
    "role": "easy",
    "sport": "run",
    "planned_km": 8.0,
    "planned_min": 50,
    "link_status": None,
    "feedback_due": False,
    "feedback_for": None,
    "extra": "dropped",
}
# plan_tracking.recent_pain's answer: pain 5 after yesterday's long run, no hard plan session left today.
PAIN = {
    "workout_key": "20260317-run",
    "date": PREV,
    "role": "long",
    "sport": "run",
    "pain": 5,
    "pain_location": "calf",
    "sharp": False,
    "hard_left": False,
}


_V3 = object()  # fake_tracking's day_pain default: a module without recent_day_pain (the v3 lookup)


def fake_tracking(
    store="store",
    session=SESSION,
    ours=None,
    counts=None,
    raise_in=None,
    gate=None,
    account="fp-1",
    pain=None,
    day_pain=_V3,
):
    """A stand-in for plan_tracking (the lead's module): records its calls. day_pain: recent_day_pain's answer
    (rules v4); left out, the module has no recent_day_pain."""
    import types

    mod = types.ModuleType("plan_tracking")
    mod.calls = []

    def step(name, *args):
        mod.calls.append((name,) + args)
        if gate is not None and name == "refresh_links":
            gate.wait(5)  # a stuck database until the test releases it
        if raise_in == name:
            raise RuntimeError("db down: secret row value")

    def configured_store():
        step("configured_store")
        return store

    def account_fp(st, pid):
        step("account_fp", st, pid)
        return account

    def refresh_links(st, fp, day, activities, scheduled, *, tz=None, today=None):
        step("refresh_links", st, fp, day, activities, scheduled, tz)
        mod.refresh_today = today
        return "state-1"

    def today_plan(st, fp, day, *, state="unset"):
        step("today_plan", st, fp, day)
        assert state == "state-1", state  # the lookup hands refresh_links' state over
        return copy.deepcopy(session)

    def ours_by_garmin_id(st, fp, ids, *, state="unset"):
        step("ours_by_garmin_id", st, fp, list(ids))
        assert state == "state-1", state
        return {i: row for i, row in (ours or {}).items() if i in ids}

    def week_counts(st, fp, week_start, *, state="unset"):
        step("week_counts", st, fp, week_start)
        return copy.deepcopy(counts)

    def recent_pain(st, fp, day, *, state="unset"):
        step("recent_pain", st, fp, day)
        assert state == "state-1", state
        return copy.deepcopy(pain)

    def recent_day_pain(st, fp, day, *, state="unset"):
        step("recent_day_pain", st, fp, day)
        assert state == "state-1", state
        return copy.deepcopy(day_pain)

    for fn in (configured_store, account_fp, refresh_links, today_plan, ours_by_garmin_id, week_counts, recent_pain):
        setattr(mod, fn.__name__, fn)
    if day_pain is not _V3:
        mod.recent_day_pain = recent_day_pain
    return mod


def plan_client():
    data = default_data()
    data[f"stats:{DAY}"]["userProfileId"] = PROFILE
    data[f"activities:{DAY}"] = with_activity_ids(fixture("activities_today"))
    return FakeClient(data)


def pain_client(hard_today=False):
    """The fixtures with the profile id and no activity today (today's easy run still to do); hard_today:
    the threshold run moved from tomorrow to today."""
    data = default_data()
    data[f"stats:{DAY}"]["userProfileId"] = PROFILE
    if hard_today:
        data["schedule"]["data"]["workoutScheduleSummariesScalar"][1]["scheduleDate"] = DAY
    return FakeClient(data)


def hard_today():
    """pain_client with today's hard session, for the check-in tests."""
    return pain_client(hard_today=True)


def stable(status):
    """A status as text without its call timings, to compare two runs byte for byte."""
    status = dict(status)
    status.pop("sources", None)
    return sc.compact_json(status)


def without_unchecked(status):
    """`status` without what it says when today's red-flag marks could not be read (1.4.5), which must be there: the
    note, its line of the report text and the entry of "missing"."""
    status = dict(status, missing=list(status["missing"]))
    assert status.pop("unchecked_note") == ds.UNCHECKED_NOTE_EN and status["missing"].pop() == ds.MISSING_MARKS
    if "text" in status:
        line = "- " + sc.md_escape(ds.UNCHECKED_NOTE_EN) + "\n"
        assert status["text"].count(line) == 1, status["text"]
        status["text"] = status["text"].replace(line, "")
    return status


def checkin(**kw):
    """A stored check-in: every field null (not answered) but the ones given."""
    record = dict.fromkeys(ds.CHECKIN_KEYS)
    record.update(kw)
    return record


def fake_checkin(record=None, enabled=True, raise_in=None, gate=None, unavailable=False):
    """A stand-in for ext/checkin.py (the check-in lane's module): checkin_for(account, day) and enabled();
    unavailable: it has CheckinUnavailable, which checkin_for raises when raise_in names it."""
    import types

    mod = types.ModuleType("checkin")
    mod.calls = []
    if unavailable:

        class CheckinUnavailable(RuntimeError):
            pass

        mod.CheckinUnavailable = CheckinUnavailable

    def enabled_():
        mod.calls.append(("enabled",))
        if raise_in == "enabled":
            raise RuntimeError("db down: secret row value")
        return enabled

    def checkin_for(account, day):
        mod.calls.append(("checkin_for", account, day))
        if gate is not None:
            gate.wait(5)
        if raise_in == "checkin_for":
            raise (mod.CheckinUnavailable if unavailable else RuntimeError)("db down: secret row value")
        return copy.deepcopy(record)

    mod.enabled = enabled_
    mod.checkin_for = checkin_for
    return mod


# --- the explain pack (1.3.2): the decisions of these days are recorded from the code before the pack -------------

# Each day: the fixtures with some values changed (golden_payloads), mostly at a rule's edge. explain_golden.json
# holds, per day, the decision fields and a hash of the whole answer without "explain", recorded on 1.3.1's code
# before the explain pack existed: the pack must leave every one of them as it was.
GOLDEN_DAYS = {
    "fixtures": {},
    "fixtures_hard": {"today": "hard"},
    "calendar_unknown": {"today": "unknown"},
    "nothing_planned": {"today": "none"},
    "low_hrv_at_edge": {"hrv": 53},
    "low_hrv_one_above": {"hrv": 54},
    "low_hrv_from_overnight": {"hrv": None, "overnight_hrv": 50},
    "high_rhr_at_edge": {"rhr": 51},
    "high_rhr_one_below": {"rhr": 50},
    "short_sleep": {"sleep_s": 19800, "prev_s": 25000},
    "short_sleep_by_seconds": {"sleep_s": 21564, "prev_s": 25000},
    "short_sleep_prev_unknown": {"sleep_s": 19800, "prev_s": None},
    "sleep_rounds_to_six": {"sleep_s": 21590},
    "sleep_debt": {"sleep_s": 19800, "prev_s": 20000},
    "sleep_debt_cleared": {"sleep_s": 21600, "prev_s": 20000},
    "low_readiness_at_edge": {"readiness": 39},
    "readiness_at_threshold": {"readiness": 40},
    "load_spike_status": {"acwr_status": "HIGH", "acute": 700, "chronic": 582},
    "load_spike_very_high": {"acwr_status": "VERY_HIGH", "acute": 1000, "chronic": 582},
    "load_spike_ratio": {"acwr_status": None, "acute": 880, "chronic": 582},
    "load_ratio_at_red_edge": {"acwr_status": None, "acute": 873, "chronic": 582},
    "load_rising_ratio_over_status": {"acwr_status": "OPTIMAL", "acute": 763, "chronic": 582},
    "load_rising_at_edge": {"acwr_status": "OPTIMAL", "acute": 757, "chronic": 582},
    "load_status_high_ratio_low": {"acwr_status": "HIGH", "acute": 600, "chronic": 582},
    "hrv_trend_all_below": {"hrv_7d": 52, "trend": [(53, 55), (54, 55)]},
    "hrv_trend_today_not_below": {"hrv_7d": 55, "trend": [(53, 55), (54, 55)]},
    "hrv_trend_earlier_not_below": {"hrv_7d": 52, "trend": [(55, 55), (54, 55)]},
    "hrv_trend_day_missing": {"hrv_7d": 52, "trend": [(53, 55), None]},
    "recovery_hard_edge": {"today": "hard", "recovery_min": 393},
    "recovery_hard_below": {"today": "hard", "recovery_min": 386},
    "recovery_done_hard": {"today": "done_hard"},
    "three_yellow": {"hrv": 50, "rhr": 52, "readiness": 30},
    "red_and_yellow": {"hrv": 50, "sleep_s": 19800, "prev_s": 19000, "today": "hard"},
    "incomplete": {"sleep_s": None, "readiness": None},
    "incomplete_with_flag": {"sleep_s": None, "readiness": None, "rhr": 55},
    "no_hrv_no_rhr": {"hrv": None, "hrv_7d": None, "rhr": None},
    "all_flags": {
        "hrv": 40,
        "hrv_7d": 50,
        "trend": [(50, 55), (51, 55)],
        "rhr": 60,
        "sleep_s": 18000,
        "prev_s": 18000,
        "readiness": 20,
        "acwr_status": "VERY_HIGH",
        "acute": 1000,
        "chronic": 582,
        "today": "hard",
    },
}
_UNSET = object()


def golden_payloads(
    hrv=_UNSET,
    hrv_7d=_UNSET,
    overnight_hrv=_UNSET,
    trend=None,
    rhr=_UNSET,
    sleep_s=_UNSET,
    prev_s=_UNSET,
    readiness=_UNSET,
    recovery_min=_UNSET,
    acwr_status=_UNSET,
    acute=_UNSET,
    chronic=_UNSET,
    today="easy",
):
    """(payloads, today) for daily_status_from: the fixtures with the values given (None: Garmin has none)."""
    p = {
        "stats": fixture("stats"),
        "sleep": fixture("sleep_night"),
        "sleep_prev": fixture("sleep_prev_night"),
        "readiness": fixture("readiness"),
        "hrv": fixture("hrv_d0"),
        "hrv_d1": fixture("hrv_d1"),
        "hrv_d2": fixture("hrv_d2"),
        "training_status": fixture("training_status"),
        "activities_prev": fixture("activities_prev"),
    }
    summary = p["hrv"]["hrvSummary"]
    if hrv is not _UNSET:
        summary["lastNightAvg"] = hrv
    if hrv_7d is not _UNSET:
        summary["weeklyAvg"] = hrv_7d
    if overnight_hrv is not _UNSET:
        p["sleep"]["avgOvernightHrv"] = overnight_hrv
    for i, point in enumerate(trend or [], 1):
        if point is None:
            p[f"hrv_d{i}"] = {}
        else:
            p[f"hrv_d{i}"]["hrvSummary"]["weeklyAvg"], p[f"hrv_d{i}"]["hrvSummary"]["baseline"]["balancedLow"] = point
    if rhr is not _UNSET:
        p["stats"]["restingHeartRate"] = rhr
    for key, seconds in (("sleep", sleep_s), ("sleep_prev", prev_s)):
        if seconds is None:
            p[key] = {}
        elif seconds is not _UNSET:
            p[key]["dailySleepDTO"]["sleepTimeSeconds"] = seconds
    if readiness is None:
        p["readiness"] = []
    elif readiness is not _UNSET:
        p["readiness"][0]["score"] = readiness
    if recovery_min is not _UNSET:
        p["readiness"][0]["recoveryTime"] = recovery_min
    dto = p["training_status"]["mostRecentTrainingStatus"]["latestTrainingStatusData"]["device-a"][
        "acuteTrainingLoadDTO"
    ]
    for key, value in (
        ("acwrStatus", acwr_status),
        ("dailyTrainingLoadAcute", acute),
        ("dailyTrainingLoadChronic", chronic),
    ):
        if value is not _UNSET:
            dto[key] = value
    hard = planned("Threshold 4x8", hard_zone=4)
    days = {
        "easy": [planned("Easy aerobic run")],
        "hard": [hard],
        "done_hard": [dict(hard, completed=True), planned("Easy aerobic run")],
        "none": [],
        "unknown": None,
    }
    return p, days[today]


def golden_status(name):
    payloads, today = golden_payloads(**GOLDEN_DAYS[name])
    return ds.daily_status_from(payloads, day=dt.date(2026, 3, 18), zone=TZ, now=NOW, today=today, tomorrow=[])
