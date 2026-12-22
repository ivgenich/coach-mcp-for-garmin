"""Garmin's activity search answer, checked: what cannot be read is told apart from what is not there.

A field Garmin left out (absent or null) is normal: a strength session has no distance. A field that holds
something else than it should (a text where a number belongs, a list for an id) is Garmin's shape changing, or a
broken upload. Read as 0 or dropped, it would make a total look right and be wrong, so the readers of the week and
of a period (weekly_status, compare_periods) ask here first and give no total that such a value would be part of.

An ordinary empty value is absent too, not odd: "" anywhere, 0 for an id, and {} for a whole answer (an HTTP 204
reads as that). An empty list or object where something else belongs stays odd: its type changed.

A module of its own because both packages read the same list and neither may import the other.
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any, Dict, List, Mapping, Optional, Tuple

import status_common as sc


def absent(value: Any) -> bool:
    """True for null and for an empty text: nothing is there."""
    return value is None or (isinstance(value, str) and not value)


def amount(value: Any) -> Tuple[float, bool]:
    """(a duration or distance of 0 or more, True when it can be read). Absent, null or "" is 0, and so is a negative
    value (Garmin's "none"); anything that is no number, or one too large to be a measured one (past
    status_common.INT_MAX), cannot be read."""
    if absent(value):
        return 0.0, True
    number = sc.num(value)
    if number is None or abs(number) > sc.INT_MAX:
        return 0.0, False
    return max(0.0, float(number)), True


def odd_number(value: Any) -> bool:
    """True for a value that is there and is no number a sensor or a person could have given."""
    return not amount(value)[1]


def _no_id(value: Any) -> bool:
    """True for null, "" and 0: Garmin's "no id"."""
    return absent(value) or (not isinstance(value, bool) and value in (0, "0"))


def list_id(value: Any) -> Any:
    """An activityId as a key to tell doubles by, or None when it is no id (a list or a dict cannot be one, and two
    activities with the id 0 are no doubles)."""
    known = isinstance(value, (int, float, str)) and not isinstance(value, bool) and not _no_id(value)
    return value if known else None


def odd_id(value: Any) -> bool:
    """True for an id that is there and is none Garmin gives (a positive whole number, at times written as text)."""
    number = sc.path_int_id(value)
    return not _no_id(value) and (number is None or number > sc.INT_MAX)


def activity_items(raw: Any) -> Optional[List[Any]]:
    """The activity search answer's items: a list, or Garmin's wrapper with one. None when it holds no list where
    one belongs, so the caller cannot take it for "no activities"; {} (an HTTP 204) is no activities."""
    if absent(raw) or raw == {}:
        return []
    if isinstance(raw, dict):
        found = [raw[key] for key in ("activityList", "activities") if not absent(raw.get(key))]
        if not found:
            return [] if "activityList" in raw or "activities" in raw else None
        raw = found[0] or found[-1]
    return raw if isinstance(raw, list) else None


def _readable(item: Any, tz: dt.tzinfo) -> bool:
    """Whether an item can be put on its day and under its sport. One with no date at all is left to the caller,
    as before (Garmin always sends one)."""
    if not isinstance(item, dict):
        return False
    kind = item.get("activityType")
    if not absent(kind) and not isinstance(kind, dict):
        return False
    key = kind.get("typeKey") if kind else None
    if key is not None and not isinstance(key, str):
        return False
    given = any(not absent(item.get(name)) for name in ("startTimeLocal", "startTimeGMT"))
    return not given or sc.activity_times(item, tz)[0] is not None


def readable_activities(raw: Any, tz: dt.tzinfo, logger: logging.Logger) -> bool:
    """True when every activity of the search answer can be counted on its day and under its sport. False, with one
    log line (counts only, never a value), when the answer or one of its items cannot: a total without it would be
    too low and not say so."""
    items = activity_items(raw)
    if items is None:
        logger.warning("activity search: the answer has an unexpected shape; it is reported as missing")
        return False
    bad = sum(1 for item in items if not _readable(item, tz))
    if bad:
        logger.warning(
            "activity search: %d of %d activities have an unexpected shape; the list is reported as missing",
            bad,
            len(items),
        )
    return not bad


def odd_amounts(item: Mapping[str, Any], fields: Dict[str, str]) -> Tuple[str, ...]:
    """The names (fields: name -> Garmin's key) of an item's amounts that are there and cannot be read."""
    return tuple(name for name, key in fields.items() if odd_number(item.get(key)))
