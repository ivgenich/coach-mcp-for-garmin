"""Plan writes: the ops at preview time (commit_ops, cancel_ops) and the workout library's pages."""

from __future__ import annotations

import datetime as dt
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

import daily_status as ds
import plan_dto
import plan_store as ps

from plan_writes.base import (
    _pos_int,
    LIBRARY_LIMIT,
    LIBRARY_MAX_PAGES,
    LIVE_ROW_STATES,
    log,
    marker,
    ON_GARMIN,
    ReadFailed,
)


# --- ops at preview time -------------------------------------------------------------------------------------


def _hard_dates(
    entries: Optional[Sequence[Mapping[str, Any]]], our_ids: Set[int], lt_speed: Optional[float]
) -> List[str]:
    """Dates of calendar sessions that are not ours (by Garmin workout id: a session of the user's named "Coach ..."
    counts) and that daily_status.classify_workout calls hard or long."""
    athlete = {"lt_speed_mps": lt_speed, "lt_hr": None, "ftp_w": None}
    out = set()
    for e in entries or []:
        if _pos_int(e.get("workoutId")) in our_ids:
            continue
        day = str(e.get("scheduleDate") or "")[:10]
        c = ds.classify_workout(dict(e), None, athlete=athlete)
        if c.get("hard") or c.get("long"):
            out.add(day)
    return sorted(out)


# v4: the order of a day's writes: a swim, then a ride, then the run of a brick (after the ride); a run of a day
# with a swim after the swim. Days keep the plan's own order.
WRITE_ORDER = {"swim": 0, "bike": 1, "run": 2, "brick": 3, "race": 4, "b": 5}
ALL_SPORTS = ("swim", "bike", "run")


def written_sports(plan: Mapping[str, Any]) -> Tuple[str, ...]:
    """The sports a plan writes to Garmin: its inputs' plan_sports, else the race's own sport (run without one), and
    all three for a race sport that is not one of them (a triathlon). A sport not listed is never written: the plan
    reads it from the Garmin calendar as fixed sessions (decision D3)."""
    raw = plan.get("inputs")
    inputs: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    chosen = inputs.get("plan_sports")
    if isinstance(chosen, (list, tuple)) and chosen:
        return tuple(x for x in ALL_SPORTS if x in chosen)
    sport = inputs.get("sport") or "run"
    return (str(sport),) if sport in ALL_SPORTS else ALL_SPORTS


def ordered_sessions(
    pairs: Sequence[Tuple[Mapping[str, Any], Dict[str, Any]]],
) -> List[Tuple[Mapping[str, Any], Dict[str, Any]]]:
    """(session, DTO) pairs with each day's sessions in WRITE_ORDER (swim, ride, brick run); the days stay in the
    order the plan first names them, so a plan with one session a day keeps its order exactly."""
    first: Dict[str, int] = {}
    for s, _ in pairs:
        first.setdefault(str(s["date"]), len(first))
    return sorted(pairs, key=lambda p: (first[str(p[0]["date"])], WRITE_ORDER.get(plan_dto.session_slot(p[0]), 9)))


def commit_ops(
    plan: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    *,
    today: dt.date,
    days: int,
    tag: str,
    plan_id: str,
    fixed_hard: Sequence[str],
    lt_speed: Optional[float],
) -> Dict[str, Any]:
    """The ops of a commit token. Rows are matched to sessions by key, which names the same planned session in
    every version (plan_engine.session_key: its day, not a week number counted from today).

    Create: the runs of the window (today to today + days - 1) not on Garmin yet, and, whatever the window, every
    later session whose workout this plan already has on Garmin and that changed (it is replaced: the new workout
    first, then the old one deleted). Delete: those replaced workouts, and the plan's own workouts after today
    whose session left the plan. A rebuilt plan never plans today (plan_engine plans from tomorrow on), so a
    workout of today is replaced only when the plan still has its session today (a patched version, rule A8) and
    never deleted for being absent. A workout dated today or earlier is never replaced or deleted on any other
    path either: a session whose key's row sits on today but which is now planned on another day (a moved session
    kept next to a fresh one with its key) writes nothing. Deletes only rows on Garmin, unlinked, after today (and
    retired rows from today on: their replacement is already on Garmin)."""
    ps.check_day_sessions(plan)  # v4: at most one session per slot, one run and two sessions a day (ValueError)
    last = today + dt.timedelta(days=days - 1)
    by_key = {str(r["workout_key"]): r for r in rows}
    creates: List[Dict[str, Any]] = []
    deletes: List[Dict[str, Any]] = []
    planned: Set[str] = set()
    sports = written_sports(plan)
    for s, dto in ordered_sessions(plan_dto.session_dtos(plan)):
        day = dt.date.fromisoformat(s["date"])
        if day < today:
            continue
        key = str(s["key"])
        if plan_dto.session_sport(s) not in sports:
            continue  # v4: a sport the plan does not schedule is never written (its row, if any, is removed below)
        planned.add(key)
        digest = plan_dto.dto_hash(dto)
        row = by_key.get(key)
        same = row is not None and row["dto_hash"] == digest and row["date_local"] == day
        ours = row is not None and row["state"] in ON_GARMIN + ("unknown", "uploading", "scheduling")
        half_deleted = row is not None and row["state"] in ("unscheduling", "unscheduled", "deleting")
        if day > last and not (ours and (not same or half_deleted)):
            continue  # outside the window: only a session already on Garmin that changed (or whose earlier delete
            # is unfinished) is written again
        # An `uploaded` row (its schedule refused, rate limited or left by an expired token) is offered again: the
        # executor schedules the workout it has, without a second upload.
        if same and row is not None and row["state"] in ("scheduled", "unknown", "uploading", "scheduling"):
            continue
        if row is not None and row.get("linked_activity_id") and row["date_local"] <= today:
            continue  # done: a session linked to an activity is never written again
        if (
            row is not None
            and row["state"] in LIVE_ROW_STATES
            and row["date_local"] <= today
            and not (row["date_local"] == today == day)
        ):
            continue  # a workout dated today or earlier is never replaced; only a patched session of today (its
            # key still today, rule A8) replaces today's workout. A session whose key's row is on another day
            # (a moved session carried next to a fresh one) never takes that day's workout away.
        creates.append(
            {
                "op": "create",
                "key": key,
                "date": s["date"],
                "role": str(s["role"]),
                "hard_or_long": bool(s.get("hard_or_long")),
                "dto_hash": digest,
                "dto": plan_dto.workout_dto(s, marker=marker(tag, plan_id, key, digest)),
            }
        )
        if (
            row is not None
            and not same
            and row.get("garmin_workout_id")
            and row["state"] in ON_GARMIN
            and not row.get("linked_activity_id")
            and (row["date_local"] > today or row["date_local"] == day)
        ):
            deletes.append(_delete_op(row, retired_key(by_key, key, row["dto_hash"]), "replaced"))
    for key, row in sorted(by_key.items()):
        if key in planned or row["state"] not in ON_GARMIN or not row.get("garmin_workout_id"):
            continue
        if row.get("linked_activity_id") or row["date_local"] < today:
            continue
        retired = "~" in key
        if row["date_local"] <= today and not retired:
            continue  # the plan has no session today (it plans from tomorrow): today's workout stays
        # A retired row (key~hash: replaced by a new workout) still on Garmin is deleted by any later commit.
        deletes.append(_delete_op(row, key, "replaced" if retired else "removed"))
    return {
        "kind": "commit",
        "days": days,
        "ops": creates + deletes,
        "fixed_hard": list(fixed_hard),
        "lt_speed_mps": lt_speed,
        "issued_on": today.isoformat(),
    }


def writes_today(op: Mapping[str, Any], row: Optional[Mapping[str, Any]], today: dt.date) -> bool:
    """Whether a commit's op would still write or change the session of `today` on Garmin (1.4.6: never on a red-flag
    day). Not a delete, nor a session already on the calendar as the op has it, nor one done (linked to an activity)."""
    if op["op"] != "create" or str(op["date"]) != today.isoformat():
        return False
    if row is None or row["date_local"] != today:
        return True
    done = bool(row.get("linked_activity_id"))
    return not (done or (row["state"] == "scheduled" and row["dto_hash"] == op["dto_hash"]))


def without_today(
    ops: Sequence[Mapping[str, Any]], rows: Sequence[Mapping[str, Any]], today: dt.date
) -> List[Mapping[str, Any]]:
    """A commit's ops without today's new workouts and without the delete of the workout each would have replaced; the
    delete of a workout replaced earlier (its retired row is stored) stays."""
    by_key = {str(r["workout_key"]): r for r in rows}
    left_out = {str(o["key"]) for o in ops if writes_today(o, by_key.get(str(o["key"])), today)}
    return [
        o
        for o in ops
        if not (str(o["key"]) in left_out and o["op"] == "create")
        and not (str(o["key"]).split("~")[0] in left_out and o["op"] == "delete" and str(o["key"]) not in by_key)
    ]


def retired_key(rows: Mapping[str, Mapping[str, Any]], key: str, dto_hash: str) -> str:
    """The key a replaced row moves to: "<key>~<hash8>", or "<key>~<hash8>-<n>" when that key already holds a
    row that is not deleted (a day replaced back to an earlier content while that content's old workout is still
    on Garmin): a retired row is never overwritten, so its Garmin id stays tracked."""
    base = f"{key}~{dto_hash[:8]}"
    candidate, n = base, 1
    while candidate in rows and rows[candidate]["state"] != "deleted":
        n += 1
        candidate = f"{base}-{n}"
    return candidate


def _delete_op(row: Mapping[str, Any], key: str, reason: str) -> Dict[str, Any]:
    return {
        "op": "delete",
        "key": key,
        "date": row["date_local"].isoformat(),
        "role": str(row["role"]),
        "workout_id": row.get("garmin_workout_id"),
        "reason": reason,
    }


def cancel_ops(rows: Sequence[Mapping[str, Any]], today: dt.date) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """(the ops of a cancel token, the rows kept with their reason): the plan's own workouts after today that
    are on Garmin (or may be) and not linked to an activity. Today's workout is never deleted (kept, "today")."""
    ops, kept = [], []
    for row in rows:
        if row["state"] not in LIVE_ROW_STATES:
            continue
        item = {"key": row["workout_key"], "date": row["date_local"].isoformat(), "role": row["role"]}
        if row.get("linked_activity_id"):
            kept.append({**item, "reason": "linked to an activity"})
        elif row["date_local"] < today:
            kept.append({**item, "reason": "in the past"})
        elif row["date_local"] == today:
            kept.append({**item, "reason": "today"})
        else:
            ops.append(_delete_op(row, str(row["workout_key"]), "cancel"))
    return {"kind": "cancel", "ops": ops, "issued_on": today.isoformat()}, kept


def skip_reason(dates: Iterable[dt.date], today: dt.date, issued_on: Optional[dt.date], action: str) -> Optional[str]:
    """Why an op of a token is not run today ("in the past", "today"), or None. Checked when the token runs, for
    every op: a workout dated before today is never touched; one dated today only by a commit or apply token
    issued today (commit_ops and apply_ops let a patched session of today replace today's workout, rule A8),
    never by a token issued on an earlier day (resumed after midnight) and never by a cancel."""
    first = min(dates)
    if first < today:
        return "in the past"
    if first == today and not (action in ("commit", "apply") and issued_on == today):
        return "today"
    return None


def issued_on(payload: Mapping[str, Any]) -> Optional[dt.date]:
    """The day a token was issued (its payload's issued_on); None when missing or malformed."""
    try:
        return dt.date.fromisoformat(str(payload.get("issued_on")))
    except ValueError:
        return None


def library_pages(
    read: Callable[[int, int], Any],
    *,
    limit: int = LIBRARY_LIMIT,
    max_pages: int = LIBRARY_MAX_PAGES,
    enough: Optional[Callable[[List[Dict[str, Any]]], bool]] = None,
) -> Tuple[List[Dict[str, Any]], bool]:
    """(the workout library's items, complete): get_workouts page by page (read(start, limit)) until a page is
    shorter than `limit`, a page adds no workout not seen before (a listing that ignores `start`: incomplete),
    `max_pages` pages were read (incomplete) or `enough(items so far)` says so. ReadFailed when a page is not a
    list (None for an empty body, an object): an unreadable listing is never read as an empty library."""
    items: List[Dict[str, Any]] = []
    seen: Set[int] = set()
    for page in range(max_pages):
        payload = read(page * limit, limit)
        if not isinstance(payload, list):
            log.info("plans: the workout library answer was not a list")
            raise ReadFailed("garmin_unreadable", None)
        new = 0
        for w in payload:
            wid = _pos_int(w.get("workoutId")) if isinstance(w, dict) else None
            if wid is None or wid in seen:
                continue
            seen.add(wid)
            items.append(w)
            new += 1
        if len(payload) < limit:
            return items, True
        if new == 0:
            return items, False
        if enough is not None and enough(items):
            return items, False
    return items, False


def op_summary(ops: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    return [{"op": o["op"], "date": o["date"], "key": o["key"], "role": o["role"]} for o in ops]
