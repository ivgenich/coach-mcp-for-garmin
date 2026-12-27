"""When the server keeps and reads its copies of planned workouts (workout_copies.py; 1.4.8, ANALYSIS_STORE=on).

analysis_tools.register() turns it on (configure). Kept: the workouts of the day and the next that a full
get_daily_status read from the Garmin calendar, and the one analyze_activity linked to an activity. Read: by
analyze_activity, when Garmin's calendar no longer gives the workout an activity did. The copy must have the
activity's workout id or its exact name (workout_copies.pick): the day and the sport alone never link one.

daily_status and analyze_activity find this module through sys.modules, so with the switch off nothing here is
imported and their answers are the same byte for byte. No function here raises: a failure is one log line with the
error's class name, and the answer goes on without the copy.
"""

from __future__ import annotations

import datetime as dt
import hmac
import logging
from typing import Any, Callable, Collection, Dict, List, Mapping, Optional, Tuple

import plan_store as ps
import status_common as sc
import workout_copies as wc
from analyze_activity import MOVED_EARLY_DAYS, MOVED_LATE_DAYS, _workout_name

log = logging.getLogger("garmin_ext.analysis")

# A calendar entry and its curated workout, as daily_status and analyze_activity read them.
Item = Tuple[Mapping[str, Any], Mapping[str, Any]]


class CopyService:
    """The two directions, over the analysis store (the account) and the copies beside it. `account` gives the
    signed-in account's fingerprint (checkin_tools.CheckinService.account, cached 6 hours)."""

    def __init__(self, store: Callable[[], Any], account: Callable[[Any], str]) -> None:
        self._store = store
        self._account = account
        self._copies: Dict[str, Any] = {}

    def _beside(self, store: Any) -> Any:
        if "copies" not in self._copies:
            self._copies["copies"] = wc.beside(store)
        return self._copies["copies"]

    def _fp(self, store: Any, profile_id: Optional[str]) -> Optional[str]:
        """The fingerprint of the profile Garmin named, or without one the signed-in account's; None when the stored
        data is another account's."""
        recorded, mismatch = store.recorded_account()
        if mismatch:
            return None
        fp = str(store.account_fp(profile_id)) if profile_id is not None else self._account(store)
        return None if recorded and not hmac.compare_digest(fp, str(recorded)) else fp

    def keep(self, items: List[Item], profile_id: Optional[str]) -> int:
        store = self._store()
        copies = self._beside(store)
        fp = self._fp(store, profile_id) if copies is not None and items else None
        if fp is None:
            return 0
        rows: Dict[Tuple[dt.date, int], Dict[str, Any]] = {}
        for entry, curated in items:
            day, workout_id = sc.strict_date(entry.get("scheduleDate")), sc.path_int_id(entry.get("workoutId"))
            if day is None or workout_id is None:
                continue
            sport = sc.sport_group(entry.get("workoutType"))
            row = wc.make_copy(fp, day, workout_id, sport, _workout_name(entry.get("workoutName")), curated)
            if row is not None:
                rows[day, workout_id] = row
        return int(copies.save(fp, list(rows.values()))) if rows else 0

    def find(
        self,
        profile_id: Optional[str],
        sport: str,
        day: dt.date,
        workout_id: Optional[int],
        name: Any,
        done: Collection[Tuple[Optional[dt.date], Optional[int]]] = (),
    ) -> Optional[Dict[str, Any]]:
        store = self._store()
        copies = self._beside(store)
        fp = self._fp(store, profile_id) if copies is not None else None
        if fp is None:
            return None
        first, last = day - dt.timedelta(days=MOVED_LATE_DAYS), day + dt.timedelta(days=MOVED_EARLY_DAYS)
        rows = [r for r in copies.find(fp, sport, first, last) if (r["day"], r["workout_id"]) not in done]
        found = wc.pick(rows, day, workout_id, wc.name_hash(fp, _workout_name(name)))
        return None if found is None else {"day": found["day"], "workout": found["steps"]}


_SERVICE: Dict[str, Optional[CopyService]] = {"svc": None}


def configure(svc: Optional[CopyService]) -> None:
    _SERVICE["svc"] = svc


def on() -> bool:
    return _SERVICE["svc"] is not None


def _label(exc: Exception) -> str:
    return exc.label() if isinstance(exc, ps.StoreError) else type(exc).__name__


def keep(items: List[Item], profile_id: Optional[str]) -> int:
    """Keep a copy of each (calendar entry, curated workout); the number kept. Never raises."""
    svc = _SERVICE["svc"]
    try:
        return svc.keep(items, profile_id) if svc is not None else 0
    except Exception as exc:  # noqa: BLE001 - no answer depends on the copies
        log.warning("workout copies: the planned workouts were not kept (%s)", _label(exc))
        return 0


def find(
    profile_id: Optional[str],
    sport: str,
    day: dt.date,
    workout_id: Optional[int],
    name: Any,
    done: Collection[Tuple[Optional[dt.date], Optional[int]]] = (),
) -> Optional[Dict[str, Any]]:
    """{"day", "workout" (curated steps)} of the copy the activity did, or None. `done`: the (day, workout id) that
    Garmin's calendar links to another activity, never used. Never raises."""
    svc = _SERVICE["svc"]
    try:
        return svc.find(profile_id, sport, day, workout_id, name, done) if svc is not None else None
    except Exception as exc:  # noqa: BLE001 - the answer goes on without the copy
        log.warning("workout copies: the copies could not be read (%s)", _label(exc))
        return None
