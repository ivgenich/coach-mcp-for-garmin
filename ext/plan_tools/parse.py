"""The plan tools' argument parsers: each bad argument is BadInput with a fixed detail, never the value."""

from __future__ import annotations

import datetime as dt
import json
import math
import re
from typing import Any, Dict, List, Optional, Tuple

import plan_bike as pb
import plan_engine as pe
import plan_store as ps
import wire

from plan_tools.texts import MAX_B_RACES, MAX_BLOCKED, MAX_OVERRIDES


class BadInput(ValueError):
    """A bad argument; str() is a fixed detail without the value."""

    __module__ = "plan_tools"  # log lines name it module.Class (log_privacy): the same in every file of the package


# --- arguments -------------------------------------------------------------------------------------------------

_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)
_GOAL_RE = re.compile(r"([0-9]{1,2}):([0-5][0-9]):([0-5][0-9])", re.ASCII)


def parse_date(value: Any, name: str) -> dt.date:
    text = str(value or "").strip()
    if not _DATE_RE.fullmatch(text):
        raise BadInput(f"{name} must be a date written YYYY-MM-DD")
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        raise BadInput(f"{name} must be a real calendar date") from None


def parse_goal(value: Any) -> Optional[int]:
    text = str(value or "").strip()
    if not text:
        return None
    m = _GOAL_RE.fullmatch(text)
    if not m:
        raise BadInput("goal_time must be H:MM:SS, for example 3:45:00")
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))


def _items(value: Any) -> List[str]:
    return [p.strip() for p in str(value or "").replace(";", ",").split(",") if p.strip()]


# The weekday names taken: the three letters, the full English name, and the usual longer abbreviations. Any
# case. Nothing else: until 1.2.1 only the first three letters were read, so "sunny" was Sunday.
_WEEKDAY_NAMES: Dict[str, int] = {
    name: day
    for day, names in enumerate(
        (
            ("mon", "monday"),
            ("tue", "tues", "tuesday"),
            ("wed", "weds", "wednesday"),
            ("thu", "thur", "thurs", "thursday"),
            ("fri", "friday"),
            ("sat", "saturday"),
            ("sun", "sunday"),
        )
    )
    for name in names
}


def parse_weekday(value: Any, name: str) -> int:
    day = _WEEKDAY_NAMES.get(str(value or "").strip().lower())
    if day is None:
        raise BadInput(f"{name} must be a weekday name: mon, tue, wed, thu, fri, sat or sun")
    return day


def parse_days(value: Any, name: str) -> Optional[Tuple[int, ...]]:
    items = _items(value)
    if not items:
        return None
    if len(items) > 7:
        raise BadInput(f"{name} lists more than 7 days")
    return tuple(sorted({parse_weekday(x, name) for x in items}))


def parse_b_races(value: Any) -> Tuple[pe.BRace, ...]:
    out = []
    items = _items(value)
    if len(items) > MAX_B_RACES:
        raise BadInput(f"b_races takes at most {MAX_B_RACES} races")
    for item in items:
        day, _, kind = item.partition(":")
        kind = kind.strip().lower() or "tri_half"
        if kind not in pe.B_RACE_KINDS:
            raise BadInput("a b_races kind must be tri_full, tri_half, tri_olympic, tri_sprint, run, bike or swim")
        out.append(pe.BRace(parse_date(day, "b_races"), kind))
    return tuple(sorted(out, key=lambda b: b.date))


def parse_blocked(value: Any) -> Tuple[dt.date, ...]:
    items = _items(value)
    if len(items) > MAX_BLOCKED:
        raise BadInput(f"blocked_dates takes at most {MAX_BLOCKED} dates")
    return tuple(sorted({parse_date(x, "blocked_dates") for x in items}))


_OVERRIDE_FIELDS = {"kind", "key", "date", "date_b", "week_start", "km", "weekday", "sport", "minutes", "m"}


def _override_number(o: Dict[str, Any], name: str, top: float) -> Optional[float]:
    """v4 (step E): an override's minutes (bike) or m (swim, metres): a number from 0 to `top`, or None."""
    value = o.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= top:
        raise BadInput(f"an override {name} must be a number from 0 to {top:g}")
    return float(value)


def parse_overrides(value: Any) -> Tuple[pe.Override, ...]:
    text = str(value or "").strip()
    if not text:
        return ()
    try:
        raw = json.loads(text)
    except (ValueError, RecursionError):  # deep nesting too
        raise BadInput("overrides must be a JSON list of edits") from None
    if not isinstance(raw, list) or not all(isinstance(o, dict) for o in raw):
        raise BadInput("overrides must be a JSON list of edits")
    if len(raw) > MAX_OVERRIDES:
        raise BadInput(f"overrides takes at most {MAX_OVERRIDES} edits")
    out = []
    for o in raw:
        if set(o) - _OVERRIDE_FIELDS or o.get("kind") not in pe.OVERRIDE_KINDS:
            raise BadInput("an override needs a known kind and only the fields named in the tool description")
        key = o.get("key") or ""
        if key and not ps.key_ok(key, retired=False):
            raise BadInput("an override key is a session's key, for example 20261206-run")
        km_value = o.get("km")
        if km_value is not None and (
            isinstance(km_value, bool) or not isinstance(km_value, (int, float)) or not 0 <= km_value <= 300
        ):
            raise BadInput("an override km must be a number from 0 to 300")
        minutes, meters = _override_number(o, "minutes", 1000), _override_number(o, "m", 20000)
        sport = o.get("sport")
        if sport is not None and sport not in ("run", "bike", "swim"):
            raise BadInput("an override sport must be run, bike or swim")
        if o["kind"] == "cap_long" and (
            (km_value is None and minutes is None and meters is None) or not (o.get("date") or key)
        ):
            raise BadInput(
                "a cap_long override needs km (minutes for a ride, m for a swim) and the long session's "
                "date (or its key)"
            )
        out.append(
            pe.Override(
                kind=o["kind"],
                key=key,
                date=parse_date(o["date"], "an override date") if o.get("date") else None,
                date_b=parse_date(o["date_b"], "an override date_b") if o.get("date_b") else None,
                week_start=parse_date(o["week_start"], "an override week_start") if o.get("week_start") else None,
                km=float(km_value) if km_value is not None else None,
                weekday=parse_weekday(o["weekday"], "an override weekday") if o.get("weekday") else None,
                sport=sport,
                minutes=minutes,
                m=meters,
            )
        )
    return tuple(out)


def parse_plan_id(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    if not text:
        return None
    if not ps.PLAN_ID_RE.fullmatch(text):
        raise BadInput("plan_id is 32 hex characters, as plan_preview returned it")
    return text


_COURSE_ID_RE = wire.COURSE_ID_RE


def parse_course_id(value: Any) -> Optional[int]:
    """Empty (no race pacing) or a Garmin course id (digits, as get_courses lists it)."""
    if isinstance(value, bool):
        raise BadInput("course_id is a course's number from get_courses")
    text = str(value if value is not None else "").strip()
    if text in ("", "0"):
        return None
    if not _COURSE_ID_RE.fullmatch(text):
        raise BadInput("course_id is a course's number from get_courses")
    return int(text)


def _commit_days(value: Any) -> int:
    import plan_writes

    try:
        return plan_writes.parse_commit_days(value)
    except plan_writes.BadInput as exc:
        raise BadInput(str(exc)) from None


def parse_distance_km(distance: str, value: Any) -> Optional[float]:
    """distance_km (a custom race distance) in metres: required for race_distance custom, refused for the others;
    3 to 42.195 km, an ultra refused with a plain text."""
    text = str(value if value is not None else "").strip()
    if distance != "custom":
        if text not in ("", "0"):
            raise BadInput("distance_km is only for race_distance custom")
        return None
    try:
        km_value = float(text)
    except ValueError:
        raise BadInput("race_distance custom needs distance_km, a number of km from 3 to 42.195") from None
    if not math.isfinite(km_value):
        raise BadInput("race_distance custom needs distance_km, a number of km from 3 to 42.195")
    cd = pe.RULES["custom_distance"]
    if km_value > float(cd["max_km"]):
        raise BadInput(pe.TEXT_ULTRA)
    if km_value < float(cd["min_km"]):
        raise BadInput("distance_km must be from 3 to 42.195")
    return round(km_value * 1000.0, 1)


SPORTS = ("run", "bike", "swim", "tri")  # the A-race sports plan_assess and plan_preview take (steps B to D)
_SPORT_NAMES = {
    "": "run",
    "run": "run",
    "running": "run",
    "bike": "bike",
    "swim": "swim",
    "swimming": "swim",
    "tri": "tri",
    "triathlon": "tri",
}


def parse_sport(value: Any) -> str:
    text = str(value if value is not None else "").strip().lower()
    if text not in _SPORT_NAMES:
        raise BadInput("sport must be run, bike, swim or tri")
    return _SPORT_NAMES[text]


def parse_plan_sports(value: Any, sport: str) -> Tuple[str, ...]:
    """plan_sports (sport names separated by commas) or () for the race's own sport (the default)."""
    items = [x.lower() for x in _items(value)]
    if not items:
        return ()
    if any(x not in ("run", "bike", "swim") for x in items) or len(set(items)) != len(items):
        raise BadInput("plan_sports names run, bike or swim, each once, separated by commas")
    out = tuple(x for x in ("swim", "bike", "run") if x in items)
    return () if out == (sport,) else out


def parse_bike_km(value: Any) -> Optional[float]:
    """A bike race's distance_km in metres (20 to 400 km), None when empty."""
    text = str(value if value is not None else "").strip()
    if text in ("", "0"):
        return None
    lo, hi = (float(x) for x in pb.RULES["event_km"])
    try:
        km_value = float(text)
    except ValueError:
        raise BadInput(f"a bike race's distance_km is a number of km from {lo:g} to {hi:g}") from None
    if not math.isfinite(km_value) or not lo <= km_value <= hi:
        raise BadInput(f"a bike race's distance_km is a number of km from {lo:g} to {hi:g}")
    return round(km_value * 1000.0, 1)


def _optional_number(value: Any, name: str, lo: float, hi: float, whole: bool = False) -> Optional[float]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise BadInput(f"{name} must be a number from {lo:g} to {hi:g}")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise BadInput(f"{name} must be a number from {lo:g} to {hi:g}") from None
    if not math.isfinite(number) or not lo <= number <= hi or (whole and number != int(number)):
        raise BadInput(f"{name} must be {'a whole' if whole else 'a'} number from {lo:g} to {hi:g}")
    return number
