"""The status tools' constants, their three exceptions, the key-mode note, and numbers and nested payloads."""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
from typing import Any, List, Optional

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
    "did not answer when this server started",  # login_retry.NotReached: no call can work yet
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
# get_weekly_status and compare_periods, when a week or period holds a multisport activity.
MULTISPORT_NOTE_EN = (
    "A multisport activity (a triathlon or a brick recorded as one) counts once, under other: its swim, ride and run "
    "are not in those sports' totals. analyze_activity lists its legs."
)
KEY_MODE_NOTE = (
    "This server reads Garmin through a Personal API key, so training readiness, training status and "
    "load, planned workouts, devices and gear are not available and are listed as missing."
)

# The report dates the tools accept: a year inside date.min and date.max (see report_date).
REPORT_DATE_MIN = dt.date(2, 1, 1)
REPORT_DATE_MAX = dt.date(9998, 12, 31)

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")  # date.weekday() order
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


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
