"""Shared helpers for the status tools in ext/ (daily_status, weekly_status).

Standard library only, so the unit tests run without garmin_mcp installed.

The Garmin client upstream hands us (garmin_mcp's _GarminProxy) is synchronous
and bounds each call with its own 90 s timeout. fetch_all() runs many such
calls in worker threads, a few at a time, under a shorter per-call budget, and
turns every failure into a recorded source with ok=False instead of an
exception: one missing Garmin endpoint never sinks a whole report, and missing
data is reported as missing, never guessed.

A failed source carries a fixed phrase from tool_errors (for example "Garmin
rate limit" or "internal error (ref 1a2b3c4d)"), never the exception text: the
original text goes to the server log once, redacted, on the "garmin_ext.status"
logger. When the serial first call of a report fails in a way every other call
would share (login, rate limit, network, stall), the report raises
SystemicFailure instead of answering an all-missing status.
"""

from __future__ import annotations

import asyncio
import contextvars
import datetime as dt
import json
import logging
import math
import os
import re
import time
import weakref
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Set, Tuple, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import tool_errors

log = logging.getLogger("garmin_ext.status")

# The report time zone is REQUIRED and has no default: a baked-in zone would be
# one person's location in a public build and would silently shift "today" for
# everyone else. launch.py --check-config refuses to start the server without a
# valid REPORT_TZ (check_report_tz below). If a tool still runs without one
# (launch.py started by hand, a test), zone() raises BadArgument with a
# one-line fix and the tool answers "Error: REPORT_TZ is not set: ..." instead
# of crashing or guessing a zone; launch.py's tool-error wrapper then gives the
# client the internal-error text with a ref and logs the original under it.
TZ_ENV = "REPORT_TZ"
TZ_EXAMPLE = "Europe/London"
_TZ_SHOWN_MAX = 64  # an echoed bad value is cut to this many characters
# Per-call budget inside a report. Upstream's proxy allows 90 s per call; a
# report would rather mark one stalled endpoint missing than wait that long.
DEFAULT_CALL_TIMEOUT_S = 30.0
# Concurrent Garmin calls per report: enough to finish in a few seconds, few
# enough not to look like a burst to Garmin's rate limiter.
DEFAULT_CONCURRENCY = 6
# Concurrent Garmin calls of all reports together, per event loop (the
# server's): two reports at once still send at most this many.
PROCESS_CONCURRENCY = 6
# Whole-report budget: calls still queued when it runs out are skipped, so a
# Garmin outage costs a report about this long, not calls x timeout.
DEFAULT_DEADLINE_S = 45.0

_ERROR_MAX = 200
# Failures of the serial first call that mean every other call would fail too
# (login missing or expired, rate limit, network down, stall): skip the rest
# instead of sending Garmin a burst of doomed requests. Data-specific failures
# (an empty day, a 404) are NOT systemic: garminconnect raises
# GarminConnectConnectionError for those too ("No data received from server",
# "API client error (404)"), and upstream's proxy appends the same "may be
# unreachable; check your network connection" hint to every such error, so
# neither the class nor the hint can be the test. Network-level failures carry
# requests/urllib3 wording, matched here. HTTP statuses are matched only in
# their error forms ("API Error 429", "(429)"): a bare "429" can be part of an
# id or a trace id in a 404 body. fetch_sync() asks this only for failures the
# tool_errors table put in the "unavailable" group (login and rate limit are
# always systemic; no data, bad input and internal errors never are).
_SYSTEMIC_MARKERS = (
    "authentication",
    "garmin login",
    "garmin-mcp-auth",
    "rate limit",
    "toomanyrequests",
    "api error 429",
    "(429)",
    "returned 429",
    "api error 401",
    "(401)",
    "api error 403",
    "(403)",
    "not authenticated",
    "timeout",
    "timed out",
    "did not return within",
    "max retries exceeded",
    "failed to establish a new connection",
    "name resolution",
    "nodename nor servname",
    "name or service not known",
    "connection refused",
    "connection reset",
    "connection aborted",
    "remote end closed",
    "network is unreachable",
)
_UPSTREAM_HINTS = ("garmin connect may be unreachable; check your network connection or try again later",)
# The source phrases (tool_errors.source_phrase) of the groups that end a report.
_SYSTEMIC_PHRASES = frozenset(
    tool_errors.source_phrase(group) for group in (tool_errors.LOGIN, tool_errors.RATE_LIMITED, tool_errors.UNAVAILABLE)
)
_TIMEOUT_PREFIX = "timeout after"  # fetch_all's own timeout: "timeout after 30s"
# Log level of a failed source by group; internal errors log at ERROR with the traceback.
_LOG_LEVELS = {
    tool_errors.LOGIN: logging.WARNING,
    tool_errors.RATE_LIMITED: logging.WARNING,
    tool_errors.UNAVAILABLE: logging.WARNING,
    tool_errors.BAD_INPUT: logging.INFO,
    tool_errors.NO_DATA: logging.DEBUG,
}


class BadArgument(tool_errors.KnownFailure, ValueError):
    """A bad tool argument, or an unset or unknown REPORT_TZ; the text says what to fix.

    The status tools answer it as "Error: <text>". Its text starts the way
    tool_errors' bad-input rows expect ("date must be YYYY-MM-DD, got ...",
    "text_format must be ..."), so the tool-error wrapper groups it as bad
    input; the REPORT_TZ texts group as internal (the server owner fixes them,
    not the caller).
    """

    __module__ = "status_common"  # log lines name it module.Class (log_privacy): the same in every file of the package


class NoData(tool_errors.KnownFailure, ValueError):
    """Garmin has nothing usable for the request (a course without elevation points); groups as no data."""

    __module__ = "status_common"  # log lines name it module.Class (log_privacy): the same in every file of the package


class SystemicFailure(tool_errors.KnownFailure):
    """The first Garmin call of a report failed in a way every other call
    would share (login, rate limit, network, stall); no other call was made.
    str() is the source phrase or fetch_all's 'timeout after Ns'."""

    __module__ = "status_common"  # log lines name it module.Class (log_privacy): the same in every file of the package


# Key mode (GARMIN_AUTH=key, ext/key_mode.py): Garmin's Personal API has no
# data for some sources. The status tools never call them: fetch_all(skip=...)
# records each as "skipped: " + NOT_WITH_KEY, and every key-mode report carries
# KEY_MODE_NOTE ("key_mode_note", and the last line of its markdown), because
# claude.ai may not deliver the server instructions that would otherwise explain the gaps (not verified:
# docs/claude-surface-check.md).
NOT_WITH_KEY = "not available with a Garmin Personal API key"
KEY_MODE_NOTE = (
    "This server reads Garmin through a Personal API key, so training readiness, training status and "
    "load, planned workouts, devices and gear are not available and are listed as missing."
)

# The report dates the tools accept: a year inside date.min and date.max (see report_date).
REPORT_DATE_MIN = dt.date(2, 1, 1)
REPORT_DATE_MAX = dt.date(9998, 12, 31)

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")  # date.weekday() order
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


# --- time ---------------------------------------------------------------------


def _tz_unset_error() -> str:
    return f"{TZ_ENV} is not set: set it to your IANA time zone name (for example {TZ_EXAMPLE}) and restart the server"


def _load_zone(name: Any) -> ZoneInfo:
    """ZoneInfo(name), or BadArgument("unknown time zone ...") for anything else.

    ZoneInfo raises ZoneInfoNotFoundError (a KeyError), ValueError, TypeError
    or OSError depending on the input; callers get one type, BadArgument (a
    ValueError).
    """
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, TypeError, OSError):
        shown = repr(name)[:_TZ_SHOWN_MAX]
        raise BadArgument(f"unknown time zone {shown}: use an IANA name such as {TZ_EXAMPLE}") from None


def check_report_tz(environ: Mapping[str, str]) -> List[str]:
    """Startup check for REPORT_TZ; [] means OK, else one error line per problem.

    Called by launch.py --check-config (with os.environ) before the server
    starts. Errors: REPORT_TZ unset or blank, or not a known IANA zone.
    Never raises.
    """
    value = environ.get(TZ_ENV)
    name = value.strip() if isinstance(value, str) else ""
    if not name:
        return [_tz_unset_error()]
    try:
        _load_zone(name)
    except ValueError as exc:
        return [f"{TZ_ENV}: {exc}"]
    return []


def tz_name() -> str:
    """REPORT_TZ (surrounding spaces dropped). BadArgument (a ValueError) when unset or blank."""
    name = (os.environ.get(TZ_ENV) or "").strip()
    if not name:
        raise BadArgument(_tz_unset_error())
    return name


def zone(name: Optional[str] = None) -> ZoneInfo:
    """The zone `name`, else REPORT_TZ. BadArgument (a ValueError, clear text) when unset or unknown."""
    if name:
        return _load_zone(name)
    env_name = tz_name()  # raises when REPORT_TZ is unset
    try:
        return _load_zone(env_name)
    except ValueError as exc:
        raise BadArgument(f"{TZ_ENV}: {exc}") from None


def now_local(tz: ZoneInfo) -> dt.datetime:
    return dt.datetime.now(tz)


def today_local(tz: ZoneInfo) -> dt.date:
    return now_local(tz).date()


def report_date(day: dt.date, name: str, value: Any) -> dt.date:
    """`day` when it lies in REPORT_DATE_MIN..REPORT_DATE_MAX, else BadArgument naming the argument `name`.

    A report also reads the days around its date (the daily status the day
    before and after it and two more days of HRV, the weekly status 89 days
    of weigh-ins), and date arithmetic past year 1 or 9999 raises
    OverflowError, which would answer a bad argument as an internal error.
    The text names YYYY-MM-DD, so the tool-error wrapper gives the date
    detail.
    """
    if not REPORT_DATE_MIN <= day <= REPORT_DATE_MAX:
        raise BadArgument(
            f"{name} must be YYYY-MM-DD between {REPORT_DATE_MIN.isoformat()} and "
            f"{REPORT_DATE_MAX.isoformat()}, got {value!r}"
        )
    return day


_ISO_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)


def strict_date(text: Any) -> Optional[dt.date]:
    """The date `text` names when it is exactly YYYY-MM-DD (ASCII digits, a real day), else None.

    date.fromisoformat alone also takes 20261207 and 2026-W50-1 from Python 3.11 on, but not on 3.10, so the
    tools' arguments would differ between the image (3.14) and the stdlib test leg (3.10), and the error texts
    say YYYY-MM-DD (1.4.1 review R7). The caller strips spaces when it allows them.
    """
    if not isinstance(text, str) or not _ISO_DAY.fullmatch(text):
        return None
    try:
        return dt.date.fromisoformat(text)
    except ValueError:  # 2026-02-30
        return None


def parse_date(value: Optional[str], tz: ZoneInfo) -> dt.date:
    """'' or None -> today in tz; 'YYYY-MM-DD' -> that date; else BadArgument (a ValueError).

    A date outside REPORT_DATE_MIN..REPORT_DATE_MAX is a BadArgument too (report_date).
    """
    if value is None or not str(value).strip():
        return today_local(tz)
    day = strict_date(str(value).strip())
    if day is None:
        raise BadArgument(f"date must be YYYY-MM-DD, got {value!r}")
    return report_date(day, "date", value)


def failure_place(exc: BaseException) -> str:
    """Where an exception was raised, for a log line: "plan_tracking.py:602 day_sessions" (the innermost
    frame's file name without its folder, line and function). Never the exception's message or a value. ""
    for an exception that was never raised."""
    tb = exc.__traceback__
    if tb is None:
        return ""
    while tb.tb_next is not None:
        tb = tb.tb_next
    code = tb.tb_frame.f_code
    return f"{os.path.basename(code.co_filename)}:{tb.tb_lineno} {code.co_name}"


def log_soft_failure(logger: logging.Logger, text: str, exc: BaseException, expected: Tuple[type, ...] = ()) -> None:
    """One log line for a failure that a best-effort reader answers around (the report goes on without that
    part). An `expected` class (a database that did not answer) is a warning with the class name, as before.
    Anything else is most likely a programming error or a changed shape (a KeyError, a TypeError): an ERROR
    with the class name and failure_place(), so it does not hide as one warning among outages. Neither line
    holds the exception's message: it can hold a value from Garmin, the store or the caller."""
    name = type(exc).__name__
    if isinstance(exc, expected):
        logger.warning("%s (%s)", text, name)
        return
    place = failure_place(exc)
    logger.error("%s (%s%s): not a database failure, likely a bug", text, name, f" at {place}" if place else "")


def en_date(d: dt.date) -> str:
    """10 Nov (day, short month name): no day/month order to misread."""
    return f"{d.day} {MONTHS[d.month - 1]}"


def en_weekday(d: dt.date, short: bool = False) -> str:
    """Tuesday, or Tue when short."""
    name = WEEKDAYS[d.weekday()]
    return name[:3] if short else name


# Hebrew, Arabic, Syriac, Thaana, NKo, Samaritan and their presentation forms
# (U+FEFF, the byte order mark, is not right-to-left).
_RTL_RE = re.compile("[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc]")


def isolate(name: Any) -> Any:
    """A right-to-left name (Hebrew, Arabic) wrapped in FIRST STRONG ISOLATE ...
    POP DIRECTIONAL ISOLATE, so it keeps its own word order inside an English
    line: without them, a Hebrew name followed by "5x1000" shows the number on
    the wrong side. Other names come back unchanged. The marks are invisible."""
    if isinstance(name, str) and _RTL_RE.search(name):
        return f"\u2068{name}\u2069"
    return name


def hours_to_hmm(hours: Any) -> Optional[str]:
    """6.85 -> '6:51'. None for anything that is not a number."""
    h = num(hours)
    if h is None or h < 0:
        return None
    total_min = int(round(h * 60))
    return f"{total_min // 60}:{total_min % 60:02d}"


def sleep_hours(hours: float) -> float:
    """A night's hours as the sleep rules compare them with their limit, rounded to 2 places: daily_status's
    sleep_hours and weekly_status's nights_under_6h, so a 21,590 s night is "under 6 h" in neither (1.4.1 review
    C33: weekly compared the raw hours)."""
    return round(hours, 2)


# --- report text (shared by daily_status and weekly_status) ---------------------

NO_VALUE = "no data"  # a null value in the report text
_MD_SPECIAL_RE = re.compile(r"([\\`*_\[\]<>#|~])")


def text_format(value: Any) -> str:
    """A report's text_format argument: '' (none) or 'markdown'; stripped and lower-cased, so ' Markdown '
    counts and blank or None means none. Anything else is BadArgument("text_format must be ...")."""
    fmt = value.strip().lower() if isinstance(value, str) else value
    if not fmt:
        return ""
    if fmt != "markdown":
        raise BadArgument(f"text_format must be '' or 'markdown', got {value!r}")
    return fmt


def local_now(zone: ZoneInfo, now: Optional[dt.datetime] = None) -> dt.datetime:
    """`now` in `zone` (a naive `now` is taken as wall-clock time there); the current time when None."""
    if now is None:
        return now_local(zone)
    return now.replace(tzinfo=zone) if now.tzinfo is None else now.astimezone(zone)


def word_count(text: str) -> int:
    """Words of a markdown report text; '**' counts as a space, so bold never joins two words."""
    return len(re.sub(r"\*\*", " ", text or "").split())


def md_escape(text: str) -> str:
    """Markdown special characters escaped with a backslash (~ too: '~~x~~' in a name is no strikethrough)."""
    return _MD_SPECIAL_RE.sub(r"\\\1", text)


def num_txt(value: Any) -> str:
    """A JSON number as report text: whole numbers without a decimal point, others to at most 2 decimals
    without trailing zeros (1.5, 1.23); NO_VALUE for anything that is not a number."""
    v = num(value)
    if v is None:
        return NO_VALUE
    if isinstance(v, int):
        return str(v)
    if float(v).is_integer():
        return str(int(v))
    text = f"{v:.2f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


# --- numbers and nested payloads ----------------------------------------------


INT_MAX = 2**53  # the largest int every float holds exactly; Garmin sends none larger


def num(value: Any) -> Optional[float]:
    """A finite real number, else None (bools, strings, NaN, infinity and None are not numbers).

    Infinity passed before 1.4.1 (review R18): a Garmin value of 1e999 (JSON reads it as inf) then reached the
    rules and the rounding, where round(inf) raises OverflowError. So did an int past 2**53 (review C13): JSON reads
    a 400-digit number as an int that no float holds, and the rules' division raised OverflowError.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):  # NaN, inf, -inf
        return None
    if isinstance(value, int) and abs(value) > INT_MAX:
        return None
    return value


def rnd(value: Any, ndigits: int = 0) -> Optional[float]:
    """round() that passes None through and returns int for ndigits=0."""
    v = num(value)
    if v is None:
        return None
    r = round(v, ndigits)
    return int(r) if ndigits == 0 else r


def acwr_ratio(acute: Any, chronic: Any, garmin_ratio: Any) -> Optional[float]:
    """Acute:chronic workload ratio, 2 decimals, computed from the two loads.

    Garmin's own dailyAcuteChronicWorkloadRatio is cut (not rounded) to one
    decimal: acute 654 and chronic 948 come back as 0.6, not 0.69, which can
    hide a ratio just over a threshold (1.39 reads 1.3). Garmin's ratio is only
    the fallback when a load is missing or chronic is 0.
    """
    a, c = num(acute), num(chronic)
    if a is not None and c is not None and a >= 0 and c > 0:
        return round(a / c, 2)
    r = num(garmin_ratio)
    return round(r, 2) if r is not None and r >= 0 else None


def dig(obj: Any, *path: Any, default: Any = None) -> Any:
    """Safe nested lookup: dig(d, "hrvSummary", "baseline", "balancedLow").

    Integer keys index lists. Any miss, or a None on the way, returns default.
    """
    cur = obj
    for key in path:
        if isinstance(key, int) and not isinstance(key, bool):
            if isinstance(cur, (list, tuple)) and -len(cur) <= key < len(cur):
                cur = cur[key]
            else:
                return default
        elif isinstance(cur, dict) and key in cur:
            cur = cur[key]
        else:
            return default
        if cur is None:
            return default
    return cur


def key_paths(obj: Any, max_depth: int = 3, max_keys: int = 300) -> List[str]:
    """Key paths of a payload without its values ("dailySleepDTO.sleepTimeSeconds").

    For checking Garmin field names against a live response without copying
    any personal value. Lists contribute their first element as "[]".
    """
    out: List[str] = []

    def walk(node: Any, prefix: str, depth: int) -> None:
        if len(out) >= max_keys or depth > max_depth:
            return
        if isinstance(node, dict):
            for k in sorted(node, key=str):
                path = f"{prefix}.{k}" if prefix else str(k)
                out.append(path)
                if len(out) >= max_keys:
                    return
                walk(node[k], path, depth + 1)
        elif isinstance(node, list) and node:
            walk(node[0], f"{prefix}[]", depth + 1)

    walk(obj, "", 1)
    return out


def compact_json(obj: Any) -> str:
    """One-line JSON, Hebrew kept as text (tool results are read by people)."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


# --- Garmin times -------------------------------------------------------------

_TS_RE = re.compile(r"^\s*(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?")


def parse_garmin_time(value: Any) -> Optional[dt.datetime]:
    """Naive datetime from Garmin's text times, or None.

    Reads "2026-03-18T05:58:41.0", "2026-03-18 05:58:41" and "2026-03-18 05:58"
    (any fraction, no zone; anything after the seconds is ignored). Whether the
    clock is local or GMT is the caller's to know: Garmin names it in the key
    (startTimeLocal, startTimeGMT). datetime.fromisoformat on Python 3.10
    rejects a one-digit fraction, so this does not use it. A date alone is not
    a time: None.
    """
    if not isinstance(value, str):
        return None
    m = _TS_RE.match(value)
    if not m:
        return None
    y, mo, d, h, mi, s = m.groups()
    try:
        return dt.datetime(int(y), int(mo), int(d), int(h), int(mi), int(s or 0))
    except ValueError:
        return None


def _iso_date(value: Any) -> Optional[dt.date]:
    """The date of "YYYY-MM-DD..." text, else None."""
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def activity_times(
    activity: Mapping[str, Any], tz: dt.tzinfo, day: Optional[dt.date] = None
) -> Tuple[Optional[dt.date], Optional[dt.datetime]]:
    """(local start date, naive local start time) of an activity-list item.

    startTimeLocal is the watch's own wall clock, so it wins: its date is the
    activity's day even when the watch was in another zone than tz. Without it,
    startTimeGMT is converted to tz. day is the local date the list was asked
    for (a one-day query, as the daily report makes): Garmin filed the activity
    under that day, so without startTimeLocal the date is day, not the GMT time
    read in tz (a late run abroad would fall on the next day). The time is None
    when startTimeLocal has a date only; (None, None) when nothing gives a date.
    """
    raw_local = activity.get("startTimeLocal")
    local = parse_garmin_time(raw_local)
    if local is not None:
        return local.date(), local
    local_day = _iso_date(raw_local)
    if local_day is not None:
        return local_day, None
    gmt = parse_garmin_time(activity.get("startTimeGMT"))
    moment: Optional[dt.datetime] = None
    if gmt is not None:
        try:
            moment = gmt.replace(tzinfo=dt.timezone.utc).astimezone(tz).replace(tzinfo=None)
        except (OverflowError, ValueError):
            moment = None
    if day is not None:
        return day, moment
    return (moment.date(), moment) if moment is not None else (None, None)


# --- workout steps -------------------------------------------------------------


def step_distance_m(step: Mapping[str, Any]) -> Optional[float]:
    """Length in meters of a workout step that ends on distance, else None.

    Reads upstream's curated step (end_condition / end_condition_value) or
    Garmin's raw step (endCondition.conditionTypeKey / endConditionValue).
    The value is meters in every pool, a yard pool too (spike S0.3: a 25 yd
    pool workout's distance steps add up to its estimatedDistanceInMeters);
    the pool's unit only says how the watch shows the step.
    """
    condition = step.get("end_condition")
    if condition is None:
        end = step.get("endCondition")
        condition = end.get("conditionTypeKey") if isinstance(end, Mapping) else None
    if condition != "distance":
        return None
    value = num(step["end_condition_value"] if "end_condition_value" in step else step.get("endConditionValue"))
    if value is None or value <= 0:
        return None
    return value


# --- sports -------------------------------------------------------------------


def sport_group(type_key: Any) -> str:
    """Garmin activity/workout type key -> run | bike | swim | other.

    Covers running, treadmill_running, trail_running, virtual_run, cycling,
    road_biking, virtual_ride, indoor_cycling, lap_swimming,
    open_water_swimming and friends. Motor sports (motorcycling, ...) are
    other, not bike.
    """
    key = str(type_key or "").lower()
    if "swim" in key:
        return "swim"
    if "run" in key:
        return "run"
    if "motor" not in key and any(part in key for part in ("cycl", "bik", "ride")):
        return "bike"
    return "other"


def completion_sport(type_key: Any) -> str:
    """The "sport" the completion matchers pair on, from a Garmin type key.

    run / bike / swim pair by sport group. "other" lumps strength, yoga,
    walking and the rest together, so those pair by their own type key,
    lower-cased: a walk must not complete a strength workout. No type key
    gives "other".
    """
    group = sport_group(type_key)
    if group != "other":
        return group
    if isinstance(type_key, str) and type_key.strip():
        return type_key.strip().lower()
    return "other"


def match_completions(scheduled: List[Dict[str, Any]], activities: List[Dict[str, Any]]) -> List[bool]:
    """Which scheduled workouts were done; shared by the daily and weekly reports.

    Garmin rarely links a finished activity to its scheduled workout
    (associatedActivityId stays null), so a workout also counts as done when an
    activity of the same sport group happened on the same local date. Each
    activity completes at most one workout; linked activities are never reused.

    scheduled:  [{"date": "YYYY-MM-DD", "sport": "run|bike|swim|other",
                  "activity_id": <associatedActivityId or None>}, ...]
    activities: [{"date": "YYYY-MM-DD" (local start date), "sport": ...,
                  "id": <activityId>}, ...] in start-time order.
    Returns one bool per scheduled workout, in order. Ids stay internal.
    """
    return [shift is not None for shift in match_completion_shifts(scheduled, activities, 0)]


def _signed_day_gap(activity_day: Any, planned_day: Any) -> Optional[int]:
    """activity_day - planned_day in whole days (negative = done early); None when either is not a date."""
    try:
        return (dt.date.fromisoformat(str(activity_day)) - dt.date.fromisoformat(str(planned_day))).days
    except ValueError:
        return 0 if activity_day is not None and activity_day == planned_day else None


def _moment(value: Any) -> Optional[dt.datetime]:
    """A naive datetime from a datetime, a date (its midnight) or Garmin / ISO text; None otherwise."""
    if isinstance(value, dt.datetime):
        return value.replace(tzinfo=None)
    if isinstance(value, dt.date):
        return dt.datetime(value.year, value.month, value.day)
    parsed = parse_garmin_time(value)
    if parsed is not None:
        return parsed
    day = _iso_date(value)
    return dt.datetime(day.year, day.month, day.day) if day is not None else None


# (activity index or None, signed day gap): what completed a workout.
Pair = Tuple[Optional[int], int]


def match_completion_pairs(
    scheduled: List[Dict[str, Any]],
    activities: List[Dict[str, Any]],
    *,
    max_early_days: int,
    max_late_days: int,
    not_before: Any = None,
) -> List[Optional[Pair]]:
    """Per scheduled workout: (activity index, signed day gap) of what completed it, or None.

    scheduled:  [{"date": "YYYY-MM-DD", "sport": <completion_sport or None>,
                  "activity_id": <associatedActivityId or None>}, ...]
    activities: [{"date": "YYYY-MM-DD" (local start date), "start": <local
                  start time: datetime or Garmin text, optional>, "sport": ...,
                  "id": <activityId or None>}, ...] in start-time order.

    The gap is activity date - planned date in days (negative = done early).
    A workout Garmin linked (activity_id) is done whatever the dates: its pair
    names the activity with that id when it is in the list (the gap from the
    dates, 0 when they cannot be compared), else (None, 0); that activity
    completes nothing else. Any other workout is completed by an activity of
    the same non-None sport from max_early_days before to max_late_days after
    its date. not_before (a datetime, a date = its midnight, or text) drops
    every activity that started before it (its "start", else its date's
    midnight; an activity with neither is kept): the weekly report passes the
    week's first day, so the week before never counts.

    The matching completes as many workouts as possible (planned Tue + Wed,
    runs Mon + Tue gives Mon->Tue and Tue->Wed, not Tue->Tue alone); among
    those matchings it has as many same-day matches as possible, then as many
    1 day away, and so on, so a moved session never takes the activity of a
    session done on its own day when another activity keeps the count. Ties
    go to the earlier workout and, for it, the earlier activity in list order.
    Each activity completes at most one workout.
    """
    early = max(0, int(max_early_days))
    late = max(0, int(max_late_days))
    floor = _moment(not_before) if not_before is not None else None
    linked_ids = {s.get("activity_id") for s in scheduled if s.get("activity_id") is not None}
    used = {i for i, act in enumerate(activities) if act.get("id") is not None and act.get("id") in linked_ids}
    if floor is not None:
        for i, act in enumerate(activities):
            started = _moment(act.get("start")) or _moment(act.get("date"))
            if started is not None and started < floor:
                used.add(i)
    pairs: List[Optional[Pair]] = [None] * len(scheduled)
    for n, item in enumerate(scheduled):
        linked = item.get("activity_id")
        if linked is None:
            continue
        index = next(
            (i for i, act in enumerate(activities) if act.get("id") is not None and act.get("id") == linked), None
        )
        gap = _signed_day_gap(activities[index].get("date"), item.get("date")) if index is not None else None
        pairs[n] = (index, gap if gap is not None else 0)

    def gap_of(n: int, i: int) -> Optional[int]:
        """Signed day gap when activity i may complete workout n (same sport, inside the window), else None."""
        act, item = activities[i], scheduled[n]
        if act.get("sport") is None or act.get("sport") != item.get("sport"):
            return None
        gap = _signed_day_gap(act.get("date"), item.get("date"))
        if gap is None or (-gap > early if gap < 0 else gap > late):
            return None
        return gap

    free = [n for n in range(len(scheduled)) if scheduled[n].get("activity_id") is None]
    open_acts = [i for i in range(len(activities)) if i not in used]
    for n, i in _best_matching(free, open_acts, gap_of, max(early, late)).items():
        pairs[n] = (i, cast(int, gap_of(n, i)))  # only pairs whose gap is not None are matched
    return pairs


def _best_matching(
    rows: List[int], cols: List[int], gap_of: Callable[[int, int], Optional[int]], widest: int
) -> Dict[int, int]:
    """row -> col: the most pairs; among those the most with |gap| 0, then 1, ...; then the earlier row with
    the earlier column. Exact integer weights (one more pair outweighs any gap profile, one more pair at a
    smaller gap outweighs every larger gap, the gap profile outweighs the tie-break), solved as an assignment
    (Hungarian method, O(rows^2 * cols)) with one "no match" column per row."""
    edges = {(r, c): g for r in rows for c in cols if (g := gap_of(r, c)) is not None}
    if not edges:
        return {}
    rows = [r for r in rows if any((r, c) in edges for c in cols)]  # order kept: the tie-break reads it
    cols = [c for c in cols if any((r, c) in edges for r in rows)]
    n_rows, n_cols = len(rows), len(cols)
    base = n_cols + 1
    tie_span = base**n_rows  # every tie-break total is below it
    level = [tie_span * (n_rows + 1) ** (widest - g) for g in range(widest + 1)]
    pair_bonus = tie_span * (n_rows + 1) ** (widest + 1)

    def profit(a: int, b: int, g: int) -> int:
        return int(pair_bonus + level[min(abs(g), widest)] + (n_cols - b) * base ** (n_rows - 1 - a))

    top = max(profit(a, b, edges[(r, c)]) for a, r in enumerate(rows) for b, c in enumerate(cols) if (r, c) in edges)
    forbidden = (n_rows + 1) * top + 1
    width = n_cols + n_rows  # real columns, then the "no match" ones
    cost = [
        [-profit(a, b, edges[(r, c)]) if (r, c) in edges else forbidden for b, c in enumerate(cols)] + [0] * n_rows
        for a, r in enumerate(rows)
    ]
    # Hungarian method (1-based potentials u, v; col_row[j] = row assigned to column j).
    u = [0] * (n_rows + 1)
    v = [0] * (width + 1)
    col_row = [0] * (width + 1)
    way = [0] * (width + 1)
    for a in range(1, n_rows + 1):
        col_row[0] = a
        j0 = 0
        minv: List[Optional[int]] = [None] * (width + 1)
        done = [False] * (width + 1)
        while True:
            done[j0] = True
            a0, delta, j1 = col_row[j0], None, 0
            for j in range(1, width + 1):
                if done[j]:
                    continue
                cur = cost[a0 - 1][j - 1] - u[a0] - v[j]
                if minv[j] is None or cur < cast(int, minv[j]):
                    minv[j], way[j] = cur, j0
                if delta is None or cast(int, minv[j]) < delta:
                    delta, j1 = minv[j], j
            step = cast(int, delta)
            for j in range(width + 1):
                if done[j]:
                    u[col_row[j]] += step
                    v[j] -= step
                else:
                    minv[j] = cast(int, minv[j]) - step
            j0 = j1
            if col_row[j0] == 0:
                break
        while j0:
            j1 = way[j0]
            col_row[j0] = col_row[j1]
            j0 = j1
    out = {}
    for j in range(1, n_cols + 1):
        a = col_row[j]
        if a and (rows[a - 1], cols[j - 1]) in edges:
            out[rows[a - 1]] = cols[j - 1]
    return out


def match_completion_shifts(
    scheduled: List[Dict[str, Any]],
    activities: List[Dict[str, Any]],
    max_shift_days: int = 0,
    *,
    max_early_days: Optional[int] = None,
    max_late_days: Optional[int] = None,
) -> List[Optional[int]]:
    """Per scheduled workout: how many days away it was done, or None if not done.

    match_completion_pairs with the gap made absolute, and 0 for a workout
    Garmin linked. max_early_days / max_late_days, when given, replace
    max_shift_days for that direction (the daily report uses 0 both ways).
    """
    early = max_shift_days if max_early_days is None else max_early_days
    late = max_shift_days if max_late_days is None else max_late_days
    pairs = match_completion_pairs(scheduled, activities, max_early_days=early, max_late_days=late)
    return [
        None if p is None else 0 if s.get("activity_id") is not None else abs(p[1]) for s, p in zip(scheduled, pairs)
    ]


# --- fetching -----------------------------------------------------------------

Call = Tuple[Callable[..., Any], Tuple[Any, ...], Dict[str, Any]]


def call(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Call:
    """Describe one client call for fetch_all: call(client.get_stats, "2026-11-10")."""
    return (fn, args, kwargs)


# Ids taken from one Garmin answer go into the path or query of the next Garmin request. Garmin's answer is
# not trusted input: a value like "x/../../userprofile-service" would steer the request to another endpoint,
# so each id must have its exact shape or the item is treated as having no id. fullmatch, not $: "$" also
# matches before a trailing newline.
_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_UUID_HEX_RE = re.compile(r"[0-9a-fA-F]{32}")
_DIGITS_RE = re.compile(r"[0-9]{1,19}")


def path_uuid(value: Any, dashless: bool = False) -> Optional[str]:
    """value if it is a canonical 8-4-4-4-12 hex UUID (or, with dashless, 32 hex digits), else None.

    Never stripped or repaired: a value with any other character is not an id.
    """
    if not isinstance(value, str):
        return None
    if _UUID_RE.fullmatch(value) or (dashless and _UUID_HEX_RE.fullmatch(value)):
        return value
    return None


def path_int_id(value: Any) -> Optional[int]:
    """A positive integer id (an int, or a string of ASCII digits), else None. bool is not an id."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and _DIGITS_RE.fullmatch(value) and int(value) > 0:
        return int(value)
    return None


# garminconnect's activity search path (Garmin.garmin_connect_activities); used when the client has none.
ACTIVITIES_PATH = "/activitylist-service/activities/search/activities"


def client_method(client: Any, name: str) -> Callable[..., Any]:
    """client.<name>(...), looked up when the call runs, in fetch_all's worker thread.

    Upstream's proxy blocks at the lookup (up to 90 s) while its background
    login is pending and raises the stored login error there once the login
    failed, so the lookup must not happen on the event loop: one report would
    stall every other request of the server, one wait per method. A missing
    client or method is one failed source. A failed lookup raises its own
    exception, unwrapped: fetch_sync groups a failure by its type and text,
    so a wrapper would turn a rate limit or a network failure into an
    internal error.
    """

    def invoke(*args: Any, **kwargs: Any) -> Any:
        fn = getattr(client, name)
        if not callable(fn):
            raise AttributeError(f"Garmin client attribute {name} is not callable")
        return fn(*args, **kwargs)

    invoke.__name__ = name
    return invoke


def activities_call(client: Any) -> Callable[..., Any]:
    """connectapi(<the client's activity search path, else ACTIVITIES_PATH>, **kwargs); the path is read in
    the worker thread too."""

    def invoke(**kwargs: Any) -> Any:
        try:
            path = getattr(client, "garmin_connect_activities", None)
        except Exception:  # noqa: BLE001 - fall back to garminconnect's path
            path = None
        return client_method(client, "connectapi")(
            path if isinstance(path, str) and path else ACTIVITIES_PATH, **kwargs
        )

    invoke.__name__ = "connectapi"
    return invoke


def _utc_stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def fetch_sync(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Dict[str, Any]:
    """Run one client call; never raises.

    -> {"ok": True, "data": <payload>, "fetched_at", "ms"} or
       {"ok": False, "error": <source phrase>, "systemic": <bool>, "group": <tool_errors group>,
        "_failure": (group, ref, original text, exception), "fetched_at", "ms"}.

    tool_errors.classify_exception() puts a failure in a group; "error" is
    that group's fixed source phrase ("no data from Garmin", "internal error
    (ref 1a2b3c4d)" with a new ref, ...), never exception text. "systemic"
    follows the group: login and rate limit always; Garmin unavailable when
    the full text names a network failure or a stall (is_systemic_error, on
    the whole chain text, not a cut copy); never no data, bad input or an
    internal error, so a bug inside a Garmin call never ends a report.
    "_failure" is for fetch_all's log line only; fetch_all removes it.
    """
    started = time.monotonic()
    result: Dict[str, Any] = {"fetched_at": _utc_stamp()}
    try:
        result["data"] = fn(*args, **kwargs)
        result["ok"] = True
    except Exception as exc:  # noqa: BLE001 - every failure becomes "missing"
        group, _detail, _root, full = tool_errors.classify_exception(exc)
        ref = tool_errors.new_ref() if group == tool_errors.INTERNAL else None
        result["ok"] = False
        result["error"] = tool_errors.source_phrase(group, ref)
        result["systemic"] = group in (tool_errors.LOGIN, tool_errors.RATE_LIMITED) or (
            group == tool_errors.UNAVAILABLE and is_systemic_error(full)
        )
        result["group"] = group
        result["_failure"] = (group, ref, full, exc)
    result["ms"] = int((time.monotonic() - started) * 1000)
    return result


def _skipped(reason: str) -> Dict[str, Any]:
    return {"ok": False, "error": f"skipped: {reason}", "fetched_at": _utc_stamp(), "ms": 0}


def is_systemic_error(error: Any) -> bool:
    """True for errors that would hit every Garmin call alike (see _SYSTEMIC_MARKERS)."""
    text = str(error or "").lower()
    for hint in _UPSTREAM_HINTS:
        text = text.replace(hint, "")
    return any(marker in text for marker in _SYSTEMIC_MARKERS)


def systemic_failure(results: Dict[str, Dict[str, Any]], first: str) -> Optional[str]:
    """Why a report's serial first call ended the report, or None.

    The first result's error when that call failed systemically (fetch_all
    then skipped every other call) and the error is the login, rate-limit or
    Garmin-unavailable source phrase or fetch_all's "timeout after Ns". None
    when the call succeeded, failed for itself only (no data, bad input, an
    internal error), or `first` is not in `results`.
    """
    res = results.get(first) if isinstance(results, dict) else None
    if not isinstance(res, dict) or res.get("ok") or not res.get("systemic"):
        return None
    error = res.get("error")
    if isinstance(error, str) and (error in _SYSTEMIC_PHRASES or error.startswith(_TIMEOUT_PREFIX)):
        return error
    return None


def _log_failure(source: str, group: str, ref: Optional[str], text: Any, exc: Optional[BaseException]) -> None:
    """One server-log line for a failed source: its original text, redacted to one line.

    An internal error logs at ERROR with its ref and traceback; the other
    groups log at WARNING (login, rate limit, Garmin unavailable), INFO (bad
    input) or DEBUG (no data). `source` is the report's own name for the
    call, never caller text.
    """
    if group == tool_errors.INTERNAL:
        log.error(
            "status source failed: ref=%s source=%s group=internal: %s",
            ref,
            source,
            tool_errors.redact_internal(text),
            exc_info=exc,
        )
        return
    level = _LOG_LEVELS.get(group, logging.WARNING)
    if log.isEnabledFor(level):
        log.log(level, "status source failed: source=%s group=%s: %s", source, group, tool_errors.redact(text))


def unusable_answer(result: Dict[str, Any], source: str, why: str) -> Dict[str, Any]:
    """A fetch that worked but whose answer cannot be used, recorded as a failed source.

    For an error Garmin reports inside a normal answer (a GraphQL error
    arrives as HTTP 200 with "data": null): the source gets the Garmin
    unavailable phrase ("an error on Garmin's side") and one "status source
    failed:" log line with `why`, a fixed text of the caller's, never
    Garmin's. The other keys of `result` stay; it is not systemic.
    """
    _log_failure(source, tool_errors.UNAVAILABLE, None, why, None)
    return dict(result, ok=False, error=tool_errors.source_phrase(tool_errors.UNAVAILABLE))


# The guard outcome of a report (launch.py's call guard, garmin_guard): a rate limit or a login failure on ANY
# source must start the guard's cooldown, also when the report still answers with what the other sources gave.
# launch.py opens a capture around each tool call (capture_outcomes); fetch_all adds the group of every such
# failed source to it; launch.py hands guard_group() of the captured groups to the guard.
_COOLDOWN_GROUPS = (tool_errors.RATE_LIMITED, tool_errors.LOGIN)  # in order of precedence
_OUTCOMES: "contextvars.ContextVar[Optional[Set[str]]]" = contextvars.ContextVar("coach_status_outcomes", default=None)


def capture_outcomes() -> Tuple[contextvars.Token[Optional[Set[str]]], Set[str]]:
    """Start collecting the cooldown groups fetch_all meets in this context: (token for end_capture, the set
    it fills). The set is shared, so a fetch_all in a copied context (a task, a worker thread) still adds to it."""
    groups: Set[str] = set()
    return _OUTCOMES.set(groups), groups


def end_capture(token: contextvars.Token[Optional[Set[str]]]) -> None:
    _OUTCOMES.reset(token)


def _note_group(group: Optional[str]) -> None:
    if group in _COOLDOWN_GROUPS:
        sink = _OUTCOMES.get()
        if sink is not None:
            sink.add(group)


def guard_group(groups: Iterable[Optional[str]]) -> Optional[str]:
    """The group the call guard should hear for a report whose sources met `groups`: rate_limited before login,
    else None (nothing that starts a cooldown)."""
    seen = set(groups)
    for group in _COOLDOWN_GROUPS:
        if group in seen:
            return group
    return None


# One semaphore per event loop (an asyncio.Semaphore belongs to the loop it first waits on; tests run many
# loops), shared by every fetch_all on that loop.
_LOOP_SEMAPHORES: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = (
    weakref.WeakKeyDictionary()
)


def _process_semaphore(loop: asyncio.AbstractEventLoop) -> asyncio.Semaphore:
    """The loop's shared semaphore of PROCESS_CONCURRENCY slots (made on first use; only the loop's thread
    calls this)."""
    sem = _LOOP_SEMAPHORES.get(loop)
    if sem is None:
        sem = _LOOP_SEMAPHORES[loop] = asyncio.Semaphore(max(1, int(PROCESS_CONCURRENCY)))
    return sem


async def fetch_all(
    calls: Dict[str, Call],
    *,
    first: Optional[str] = None,
    timeout_s: float = DEFAULT_CALL_TIMEOUT_S,
    concurrency: int = DEFAULT_CONCURRENCY,
    deadline_s: float = DEFAULT_DEADLINE_S,
    skip: Iterable[str] = frozenset(),
) -> Dict[str, Dict[str, Any]]:
    """Run named calls in worker threads; never raises (but see `skip`).

    `first` runs alone before the rest: garminconnect refreshes its OAuth token
    without a lock, so one serial call lets an expiring token refresh once
    instead of racing in parallel threads. If that call fails with a systemic
    error (auth, rate limit, network, stall), the others are skipped
    (systemic_failure() then names the reason).

    At most `concurrency` calls of this fetch_all run at once, and at most
    PROCESS_CONCURRENCY of all fetch_all calls on the same event loop together.

    A call that outlives timeout_s, or the time left of deadline_s, is recorded
    as failed; its thread is left to finish on its own. Calls that have not
    started when deadline_s runs out are recorded as skipped.

    A failed call keeps its tool_errors group in "group" (fetch_all's own
    timeouts: unavailable). A rate-limited or login failure is also added to
    the capture launch.py opened for the tool call (capture_outcomes), so the
    call guard starts its cooldown even though the report still answers.

    Each failed call writes one "status source failed:" line to the
    "garmin_ext.status" log (its own timeouts as group unavailable); skipped
    calls write none. No returned result holds fetch_sync's "_failure".

    Names in `skip` (key mode: sources Garmin's Personal API does not serve)
    are never called: each is recorded as "skipped: " + NOT_WITH_KEY, also
    when a systemic first failure skips the others. `first` in `skip` is a
    programming error: ValueError, before any call.
    """
    skip = frozenset(skip)
    if first is not None and first in skip:
        raise ValueError(f"fetch_all: first={first!r} is in skip")
    loop = asyncio.get_running_loop()
    t_end = loop.time() + max(0.0, float(deadline_s))
    sem = asyncio.Semaphore(max(1, int(concurrency)))
    shared = _process_semaphore(loop)

    async def one(name: str, spec: Call) -> Tuple[str, Dict[str, Any]]:
        fn, args, kwargs = spec
        async with sem, shared:
            budget = min(float(timeout_s), t_end - loop.time())
            if budget <= 0:
                return name, _skipped("report deadline reached")
            try:
                res = await asyncio.wait_for(asyncio.to_thread(fetch_sync, fn, *args, **kwargs), budget)
            except asyncio.TimeoutError:
                res = {
                    "ok": False,
                    "error": f"timeout after {budget:.0f}s",
                    "fetched_at": _utc_stamp(),
                    "ms": int(budget * 1000),
                    "systemic": True,
                    "group": tool_errors.UNAVAILABLE,
                }
                _log_failure(name, tool_errors.UNAVAILABLE, None, res["error"], None)
            else:
                failure = res.pop("_failure", None)
                if failure is not None:
                    _log_failure(name, *failure)
                    _note_group(failure[0])
        return name, res

    results: Dict[str, Dict[str, Any]] = {}
    if first is not None and first in calls:
        name, res = await one(first, calls[first])
        results[name] = res
        if not res.get("ok") and res.get("systemic"):
            for other in calls:
                if other in skip:
                    results[other] = _skipped(NOT_WITH_KEY)
                elif other != first:
                    results[other] = _skipped(f"{first} failed: {res.get('error')}"[:_ERROR_MAX])
            return results
    if not skip:
        rest = [one(name, spec) for name, spec in calls.items() if name != first]
        for name, res in await asyncio.gather(*rest):
            results[name] = res
        return results
    rest = [one(name, spec) for name, spec in calls.items() if name != first and name not in skip]
    gathered = dict(await asyncio.gather(*rest))
    for name in calls:
        if name != first:
            results[name] = _skipped(NOT_WITH_KEY) if name in skip else gathered[name]
    return results


def data_of(result: Optional[Dict[str, Any]]) -> Any:
    """The payload of a successful fetch, else None."""
    if isinstance(result, dict) and result.get("ok"):
        return result.get("data")
    return None


def source_meta(results: Dict[str, Dict[str, Any]], names: Optional[Iterable[str]] = None) -> Dict[str, Dict[str, Any]]:
    """{name: {ok, fetched_at, ms[, error]}} for a report's "sources" field."""
    out: Dict[str, Dict[str, Any]] = {}
    for name in names if names is not None else results:
        res = results.get(name)
        if res is None:
            continue
        meta = {"ok": bool(res.get("ok")), "fetched_at": res.get("fetched_at"), "ms": res.get("ms")}
        if not res.get("ok"):
            meta["error"] = res.get("error")
        out[name] = meta
    return out
