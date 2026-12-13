"""Plan writes: --plan-cleanup, which deletes the server's own orphan workouts from Garmin."""

from __future__ import annotations

import datetime as dt
import os
import sys
import time
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

import daily_status as ds
import plan_store as ps
import status_common as sc

from plan_writes.base import (
    _pos_int,
    classify,
    GONE,
    log,
    MARKER_HEAD,
    MAYBE,
    RATE,
    raw_client,
    ReadFailed,
    REQUEST_JOIN_S,
    REQUEST_TIMEOUT,
    run_request,
    schedule_id_of,
    SPACING_S,
)
from plan_writes.ops import library_pages


# --- --plan-cleanup --------------------------------------------------------------------------------------------

ORPHAN_RANGE_DAYS = 366  # the calendar range --orphans reads around today (a plan is at most a year long)


def _calendar(client: Any, start: dt.date, end: dt.date) -> List[Dict[str, Any]]:
    """The calendar entries from `start` to `end`; ReadFailed when the calendar cannot be read (nothing is deleted
    then: a workout is unscheduled before it is deleted, and only an entry read from the calendar can be)."""
    entries = ds.schedule_entries(client.query_garmin_graphql(ds.schedule_query(start.isoformat(), end.isoformat())))
    if entries is None:
        raise ReadFailed("calendar_unreadable", None)
    return entries


def _entries_by_workout(entries: Iterable[Mapping[str, Any]]) -> Dict[int, List[Mapping[str, Any]]]:
    out: Dict[int, List[Mapping[str, Any]]] = {}
    for e in entries:
        wid = _pos_int(e.get("workoutId"))
        if wid is not None:
            out.setdefault(wid, []).append(e)
    return out


def _orphans(client: Any, tag: str, owned: Set[int], today: dt.date) -> List[Tuple[int, List[int]]]:
    """(workout id, its calendar entry ids) of the library workouts (the logged-in account's own) with this
    install's marker that no row owns, each on the calendar today or later, never on an earlier day, never linked
    to an activity. Unscheduled ones are kept. ReadFailed when the library or the calendar cannot be read."""
    head = f"{MARKER_HEAD} {tag} "
    library, _complete = library_pages(client.get_workouts)  # a partial listing finds fewer orphans, never more
    days = _entries_by_workout(
        _calendar(client, today - dt.timedelta(days=ORPHAN_RANGE_DAYS), today + dt.timedelta(days=ORPHAN_RANGE_DAYS))
    )
    out = []
    for w in library:
        wid = _pos_int(w.get("workoutId")) if isinstance(w, dict) else None
        text = str(w.get("description") or "") if isinstance(w, dict) else ""
        if wid is None or wid in owned or not text.startswith(head):
            continue
        on = days.get(wid) or []
        if not on or any(
            str(e.get("scheduleDate") or "")[:10] < today.isoformat() or e.get("associatedActivityId") for e in on
        ):
            continue
        out.append((wid, [schedule_id_of(e) or 0 for e in on]))
    return out


def cleanup(
    store: ps.PlanStore,
    client: Any,
    today: dt.date,
    *,
    dry_run: bool,
    orphans: bool = False,
    sleep: Callable[[float], None] = time.sleep,
    join_s: float = REQUEST_JOIN_S,
) -> Dict[str, int]:
    """Delete this install's own workouts from today on, of the plans of the Garmin account logged in (linked
    ones kept); with `orphans`, also library workouts with this install's marker that no row owns (see
    _orphans()). Each workout's calendar entries are unscheduled first (read from the calendar, the stored entry
    id too); a workout whose entries could not all be unscheduled is not deleted. Counts only. Stops at a rate
    limit; nothing is deleted when the calendar cannot be read (ReadFailed)."""
    tag = store.install_tag()
    stats = client.get_stats(today.isoformat())
    profile = sc.dig(stats, "userProfileId")
    if isinstance(profile, bool) or not isinstance(profile, (int, str)) or not str(profile).strip():
        raise ReadFailed("garmin_unreadable", None)
    fp = store.account_fp(profile)
    rows = store.all_write_rows()
    mine: Dict[str, bool] = {}

    def of_this_account(pid: str) -> bool:
        if pid not in mine:
            mine[pid] = store.get_plan(fp, pid) is not None
        return mine[pid]

    owned = {int(r["garmin_workout_id"]) for r in rows if r.get("garmin_workout_id") and r["state"] != "deleted"}
    # Rows a crash left mid-request (uploading, scheduling) with a workout id are on Garmin too: the states the
    # forget guard counts (plan_store.live_workouts), so the two agree.
    candidates = [
        r
        for r in rows
        if r["state"] in ps.CLEANUP_STATES
        and r.get("garmin_workout_id")
        and not r.get("linked_activity_id")
        and r["date_local"] >= today
    ]
    todo = [r for r in candidates if of_this_account(str(r["plan_id"]))]
    other_account = len(candidates) - len(todo)
    by_workout: Dict[int, List[Mapping[str, Any]]] = {}
    if todo:
        first_day = min(r["date_local"] for r in todo) - dt.timedelta(days=1)
        last_day = max(r["date_local"] for r in todo) + dt.timedelta(days=1)
        by_workout = _entries_by_workout(_calendar(client, first_day, last_day))
        # A workout Garmin linked to an activity (associatedActivityId) is done: kept, also with PLAN_TRACKING off.
        todo = [
            r
            for r in todo
            if not any(
                _pos_int(e.get("associatedActivityId")) is not None
                for e in by_workout.get(int(r["garmin_workout_id"])) or []
            )
        ]
    counts = {"rows": len(todo), "orphans": 0, "other_account": other_account, "deleted": 0, "failed": 0}
    orphan_ids = _orphans(client, tag, owned, today) if orphans else []
    counts["orphans"] = len(orphan_ids)
    if dry_run:
        return counts
    raw = raw_client(client)
    first = True

    def send(path: str) -> str:
        nonlocal first
        if not first:
            sleep(SPACING_S)
        first = False
        status, value = run_request(raw.delete, "cleanup", join_s, "connectapi", path, timeout=REQUEST_TIMEOUT)
        if status == "ok":
            return "ok"
        return MAYBE if status == "running" else classify(value)

    def unschedule_then_delete(wid: int, sids: Sequence[int], row: Optional[Dict[str, Any]]) -> Optional[str]:
        """The outcome of the workout's delete; None when an unschedule failed (the workout stays); RATE stops."""
        if any(not sid for sid in sids):
            return None  # an entry without its id cannot be unscheduled
        for sid in sorted(set(sids)):
            outcome = send(f"workout-service/schedule/{sid}")
            if outcome == RATE:
                return RATE
            if outcome not in ("ok", GONE):
                return None
        if row is not None and row["state"] != "unscheduled":
            store.put_workout(row["plan_id"], {**row, "state": "unscheduled"})
        return send(f"workout-service/workout/{wid}")

    stopped = False
    for r in todo:
        if not ps.key_ok(r.get("workout_key")):
            # Its state could not be stored: not touched, counted as failed (fixed text, never the key).
            log.warning("plans: cleanup skipped a workout row with an unexpected key")
            counts["failed"] += 1
            continue
        wid = int(r["garmin_workout_id"])
        sids = [schedule_id_of(e) or 0 for e in by_workout.get(wid) or []]
        stored = _pos_int(r.get("garmin_schedule_id"))
        outcome = unschedule_then_delete(wid, sids + ([stored] if stored else []), r)
        if outcome == RATE:
            counts["failed"] += 1
            stopped = True
            break
        if outcome in ("ok", GONE):
            store.put_workout(r["plan_id"], {**r, "state": "deleted"})
            counts["deleted"] += 1
        else:
            counts["failed"] += 1
    if not stopped:
        for wid, sids in orphan_ids:
            outcome = unschedule_then_delete(wid, sids, None)
            if outcome == RATE:
                counts["failed"] += 1
                break
            counts["deleted" if outcome in ("ok", GONE) else "failed"] += 1
    return counts


CLEANUP_USAGE = "usage: launch.py --plan-cleanup [--dry-run] [--orphans]"


def cleanup_cli(
    environ: Mapping[str, str],
    args: Sequence[str],
    *,
    build_client: Optional[Callable[[], Any]] = None,
    build_store: Optional[Callable[[str], Any]] = None,
    out: Any = None,
    today: Optional[dt.date] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """`launch.py --plan-cleanup [--dry-run] [--orphans]`: needs DATABASE_URL and the full-mode Garmin login
    (GARMINTOKENS); works with PLAN_WRITES off. Allows only the two deletes in this process. Prints counts only."""
    out = out or sys.stderr
    flags = list(args)
    if len(set(flags)) != len(flags) or set(flags) - {"--dry-run", "--orphans"}:
        print(CLEANUP_USAGE, file=out)
        return 2
    dry_run, orphans = "--dry-run" in flags, "--orphans" in flags
    dsn = (environ.get("DATABASE_URL") or "").strip()
    if not dsn:
        print("plan cleanup: DATABASE_URL is not set", file=out)
        return 1
    if (environ.get("GARMIN_AUTH") or "").strip().lower() != "full":
        print("plan cleanup: needs GARMIN_AUTH=full (the plan's workouts were written with the full login)", file=out)
        return 1
    import garmin_paths

    try:
        store = (build_store or ps.PgPlanStore)(dsn)
        if not store.ready():
            print("plan cleanup: the plan tables do not exist; nothing to clean", file=out)
            return 0
        if not dry_run:
            garmin_paths.allow_plan_writes({"unschedule", "delete"})
        client = (build_client or _login)()
        counts = cleanup(
            store, client, today or sc.today_local(sc.zone()), dry_run=dry_run, orphans=orphans, sleep=sleep
        )
    except Exception as exc:  # noqa: BLE001 - one line, never a value
        print(f"plan cleanup: failed ({type(exc).__name__})", file=out)
        return 1
    finally:
        garmin_paths.allow_plan_writes(())
    verb = "would delete" if dry_run else "deleted"
    shown = counts["rows"] + counts["orphans"] if dry_run else counts["deleted"]
    orphan_text = (
        f"{counts['orphans']} library orphans with this install's marker"
        if orphans
        else "library orphans not checked: add --orphans"
    )
    print(
        f"plan cleanup: {verb} {shown} workout(s) ({counts['rows']} from the plan store, {orphan_text}; "
        f"{counts['other_account']} of another Garmin account kept); {counts['failed']} failed",
        file=out,
    )
    return 1 if counts["failed"] else 0


def _login() -> Any:
    """A full-mode garminconnect client from the token folder (GARMINTOKENS, upstream's default)."""
    import garmin_guard
    import garmin_paths
    import garminconnect

    garmin_paths.install_path_guard()
    garmin_guard.install_no_retries()
    garmin = garminconnect.Garmin()
    garmin.login(os.environ.get("GARMINTOKENS") or os.path.expanduser("~/.garminconnect"))
    return garmin
