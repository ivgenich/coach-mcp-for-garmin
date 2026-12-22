"""Which planned workouts were done, by size (DONE_BY_SIZE=on, off by default; 1.4.5).

Today's rule (garmin.match_completions) reads the date and the sport only, so a 7-minute commute completes a
75-minute interval ride. With the switch on, an activity must also be big enough:

- it reaches DONE_SHARE of the workout's planned time or, when one side has no time, of its planned distance;
- a workout with no planned size, or with no measure in common with the activity, keeps today's rule;
- an activity with neither a time nor a distance completes no workout that has a size.

Two activities are never added up. With a share of one half they need not be: when two parts make the whole
workout, the bigger one is at least half of it and completes it alone.

Garmin's own link always wins. Values that are missing, zero, negative or not a number count as "no value".
"""

from __future__ import annotations

import datetime as dt
import math
import os
import threading
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from status_common.base import log, num
from status_common.garmin import _signed_day_gap

DONE_SHARE = 0.5
DONE_BY_SIZE_ENV = "DONE_BY_SIZE"
DONE_BY_SIZE_WARN_BAD = "DONE_BY_SIZE must be on or off (unset means off); running with off"
DONE_BY_SIZE_INFO_ON = "a planned workout counts as done only by an activity of a fitting size (DONE_BY_SIZE=on)"
# With the switch off, once per report date per process and only when the answer would differ. Counts, no Garmin value.
DONE_BY_SIZE_LOG = "done by size, not applied: report %s: %d of %d planned workouts would change"
_LOGGED_MAX = 400  # after that many dates no more lines: a sample is enough
_LOCK = threading.Lock()
_SAID: Set[str] = set()  # "on", "bad" and the report dates whose line was logged

_UNKNOWN = math.inf  # the misfit of a pair with nothing to compare: after every pair with a known one


def _first_time(what: str) -> bool:
    with _LOCK:
        if what in _SAID or len(_SAID) >= _LOGGED_MAX:
            return False
        _SAID.add(what)
        return True


def done_by_size(environ: Optional[Mapping[str, str]] = None) -> bool:
    """DONE_BY_SIZE: True only for "on" (one INFO line per process says so). Unset or "off" is False, and so is
    any other value, with one warning line per process that does not quote it."""
    env = os.environ if environ is None else environ
    value = (env.get(DONE_BY_SIZE_ENV) or "").strip().lower()
    if value == "on":
        if _first_time("on"):
            log.info(DONE_BY_SIZE_INFO_ON)
        return True
    if value not in ("", "off") and _first_time("bad"):
        log.warning(DONE_BY_SIZE_WARN_BAD)
    return False


def _positive(value: Any) -> Optional[float]:
    number = num(value)
    return number if number is not None and number > 0 else None


def size_misfit(workout: Mapping[str, Any], activity: Mapping[str, Any]) -> Optional[float]:
    """How far the activity's size is from the workout's plan, or None when it is too small to complete it.

    Both carry "seconds" and "meters". 0 is the planned size exactly, and half as much is as far off as twice as
    much; infinity when there is nothing to compare."""
    planned = [_positive(workout.get(k)) for k in ("seconds", "meters")]
    done = [_positive(activity.get(k)) for k in ("seconds", "meters")]
    for plan, got in zip(planned, done):  # time first
        if plan is not None and got is not None:
            return abs(math.log(got) - math.log(plan)) if got >= DONE_SHARE * plan else None
    if planned != [None, None] and done == [None, None]:
        return None
    return _UNKNOWN


def match_sized_completions(scheduled: List[Dict[str, Any]], activities: List[Dict[str, Any]]) -> List[bool]:
    """match_completions with the size rule, for one day's workouts.

    The items are match_completions' with "seconds" and "meters", and on a workout "hard" (hard or long). The pair
    with the closest sizes is taken first, then the next closest of what is left, so an easy run completes the easy
    run and not the tempo listed before it. Equally close: the easier, then the smaller workout, so the harder one
    stays open. List order decides only between workouts that are the same in all of this. Never more workouts
    done than match_completions gives."""
    done = [w.get("activity_id") is not None for w in scheduled]
    linked = {w.get("activity_id") for w in scheduled if w.get("activity_id") is not None}
    edges: List[Tuple[Tuple[float, ...], int, int]] = []
    for n, workout in enumerate(scheduled):
        sport = workout.get("sport")
        if done[n] or sport is None:
            continue
        rank = (
            1.0 if workout.get("hard") else 0.0,
            _positive(workout.get("seconds")) or 0.0,
            _positive(workout.get("meters")) or 0.0,
        )
        for i, act in enumerate(activities):
            if act.get("sport") != sport or (act.get("id") is not None and act.get("id") in linked):
                continue
            misfit = size_misfit(workout, act)
            if misfit is None or _signed_day_gap(act.get("date"), workout.get("date")) != 0:
                continue
            size = (-(_positive(act.get("seconds")) or 0.0), -(_positive(act.get("meters")) or 0.0))
            edges.append(((round(misfit, 6), *rank, *size), n, i))
    used: Set[int] = set()
    for _, n, i in sorted(edges):
        if not done[n] and i not in used:
            done[n] = True
            used.add(i)
    return done


def log_size_difference(day: Optional[dt.date], now: List[bool], by_size: List[bool]) -> None:
    """With the switch off: one INFO line, once per report date, when the size rule would answer otherwise."""
    changed = sum(a != b for a, b in zip(now, by_size))
    if day is not None and changed and _first_time(day.isoformat()):
        log.info(DONE_BY_SIZE_LOG, day, changed, len(now))
