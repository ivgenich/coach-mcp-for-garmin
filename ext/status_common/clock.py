"""The report time zone, report dates, failure places in the log, and the report text helpers."""

from __future__ import annotations

import datetime as dt
import logging
import os
import re
from typing import Any, List, Mapping, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from status_common.base import (
    BadArgument,
    MONTHS,
    REPORT_DATE_MAX,
    REPORT_DATE_MIN,
    TZ_ENV,
    TZ_EXAMPLE,
    WEEKDAYS,
    _TZ_SHOWN_MAX,
    num,
)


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
    """Where an exception was raised, for a log line: "plan_tracking/state.py:602 day_sessions" (the innermost
    frame's file name, with its package folder when it is in one, line and function). Never the exception's
    message or a value. "" for an exception that was never raised."""
    tb = exc.__traceback__
    if tb is None:
        return ""
    while tb.tb_next is not None:
        tb = tb.tb_next
    code = tb.tb_frame.f_code
    folder, name = os.path.split(code.co_filename)
    if os.path.exists(os.path.join(folder, "__init__.py")):  # a file of a package: say which package
        name = f"{os.path.basename(folder)}/{name}"
    return f"{name}:{tb.tb_lineno} {code.co_name}"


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
