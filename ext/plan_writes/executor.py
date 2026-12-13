"""Plan writes: ReadFailed's reader and the Executor, which runs a token's ops on Garmin."""

from __future__ import annotations

import datetime as dt
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import daily_status as ds
import plan_store as ps
import status_common as sc
import tool_errors

from plan_writes.base import (
    _group_of,
    _json_of,
    _note_group,
    _pos_int,
    classify,
    CREATE_STATES,
    GONE,
    live_labels,
    LIVE_ROW_STATES,
    log,
    marker,
    MAX_WRITES,
    MAYBE,
    NEVER_SENT,
    ON_GARMIN,
    QUARANTINE,
    RATE,
    raw_client,
    ReadFailed,
    REASON_RETIRED_KEPT,
    REJECTED,
    REQUEST_JOIN_S,
    REQUEST_TIMEOUT,
    run_request,
    schedule_id_of,
    SPACING_S,
    WRITE_START_S,
)
from plan_writes.ops import library_pages, retired_key, skip_reason


class Executor:
    """One plan_commit or plan_cancel call: sequential writes within the budget, every state change stored
    before and after its request."""

    def __init__(
        self,
        client: Any,
        store: ps.PlanStore,
        plan: Mapping[str, Any],
        today: dt.date,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        join_s: float = REQUEST_JOIN_S,
        max_writes: int = MAX_WRITES,
        write_start_s: float = WRITE_START_S,
    ) -> None:
        self.client = client
        self.raw: Any = raw_client(client)
        self.store = store
        self.plan = plan
        self.plan_id = str(plan["plan_id"])
        self.today = today
        self.clock = clock
        self.sleep = sleep
        self.join_s = join_s
        self.max_writes = max_writes
        self.write_start_s = write_start_s
        self.started = clock()
        self.writes = 0
        self.last_write: Optional[float] = None
        self.stop: Optional[str] = None  # rate_limited, budget, network, unknown
        self.rows: Dict[str, Dict[str, Any]] = {}
        self.entries: List[Dict[str, Any]] = []
        self.read_days: List[Tuple[dt.date, dt.date]] = []  # the calendar ranges read into self.entries
        self.our_ids: Set[int] = set()
        self.tag = ""
        self.out: Dict[str, Any] = {
            "written": [],
            "replaced": [],
            "conflicts": [],
            "deleted": [],
            "kept": [],
            "failed": [],
        }
        self.refused_create = False  # Garmin refused (4xx) an upload or a schedule of this call
        self.remaining = 0
        self.waiting = False  # an unknown row of an earlier call is still in quarantine
        self.action = "commit"
        self.issued_on: Optional[dt.date] = None  # the day the token was issued (its payload's issued_on)

    # reads ----------------------------------------------------------------------------------------------------

    def _read(self, reason: str, fn: Callable[[], Any]) -> Any:
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - every read failure refuses the writes
            group = _group_of(exc)
            _note_group(group)
            log.info("plans: a Garmin read before writing failed (%s)", type(exc).__name__)
            raise ReadFailed(reason, group) from None

    def prepare(self, dates: Sequence[str]) -> None:
        """Reads before any write: the rows, the account, the calendar of the ops' dates (ReadFailed)."""
        self.tag = self.store.install_tag()
        self.rows = {str(r["workout_key"]): r for r in self.store.write_rows(self.plan_id)}
        self.our_ids = {int(r["garmin_workout_id"]) for r in self.store.all_write_rows() if r.get("garmin_workout_id")}
        stats = self._read("garmin_unreadable", lambda: self.client.get_stats(self.today.isoformat()))
        profile = sc.dig(stats, "userProfileId")
        if (
            isinstance(profile, bool)
            or not isinstance(profile, (int, str))
            or not str(profile).strip()
            or self.store.account_fp(profile) != self.plan["account_fp"]
        ):
            raise ReadFailed("other_account" if profile not in (None, "") else "garmin_unreadable", None)
        days = sorted(
            {self.today.isoformat(), *dates}
            | {r["date_local"].isoformat() for r in self.rows.values() if r["state"] == "unknown"}
        )
        first = min(days)
        start = (dt.date.fromisoformat(first) - dt.timedelta(days=1)).isoformat()
        end = (dt.date.fromisoformat(max(days)) + dt.timedelta(days=1)).isoformat()
        payload = self._read(
            "calendar_unreadable", lambda: self.client.query_garmin_graphql(ds.schedule_query(start, end))
        )
        entries = ds.schedule_entries(payload)
        if entries is None:
            raise ReadFailed("calendar_unreadable", None)
        self.entries = entries
        self.read_days = [(dt.date.fromisoformat(start), dt.date.fromisoformat(end))]
        self._mark_done()

    def _mark_done(self) -> None:
        """A row whose calendar entry carries associatedActivityId (Garmin linked the session to the activity
        that did it) counts as linked, also with PLAN_TRACKING off: it is never deleted nor written again.
        In memory only: the tracking links (plan_tracking) stay the stored authority."""
        for key, row in self.rows.items():
            wid = _pos_int(row.get("garmin_workout_id"))
            if wid is None or row.get("linked_activity_id"):
                continue
            entry = self._on_calendar(wid, row["date_local"].isoformat())
            activity = _pos_int(entry.get("associatedActivityId")) if entry is not None else None
            if activity is not None:
                self.rows[key] = {**row, "linked_activity_id": activity}

    def _on_calendar(self, workout_id: int, day: str) -> Optional[Dict[str, Any]]:
        for e in self.entries:
            if _pos_int(e.get("workoutId")) == workout_id and str(e.get("scheduleDate") or "")[:10] == day:
                return e
        return None

    def _entries_of(self, workout_id: int, day: dt.date) -> Optional[List[Dict[str, Any]]]:
        """The calendar entries of `workout_id` on `day`: from the calendar prepare() read when `day` is in its
        range, else from a read of the days around it (kept for the rest of the call). None when that read failed:
        the workout must not be deleted then (deleting a workout is not known to remove its calendar entries)."""
        if not any(a <= day <= b for a, b in self.read_days):
            start, end = day - dt.timedelta(days=1), day + dt.timedelta(days=1)
            try:
                payload = self._read(
                    "calendar_unreadable",
                    lambda: self.client.query_garmin_graphql(ds.schedule_query(start.isoformat(), end.isoformat())),
                )
            except ReadFailed as exc:
                if exc.group == tool_errors.RATE_LIMITED:
                    self.stop = "rate_limited"
                return None
            entries = ds.schedule_entries(payload)
            if entries is None:
                return None
            # The new range's entries replace what an earlier read saw of those days.
            self.entries = [
                e
                for e in self.entries
                if not start.isoformat() <= str(e.get("scheduleDate") or "")[:10] <= end.isoformat()
            ] + entries
            self.read_days.append((start, end))
        return [
            e
            for e in self.entries
            if _pos_int(e.get("workoutId")) == workout_id and str(e.get("scheduleDate") or "")[:10] == day.isoformat()
        ]

    def _save(self, key: str, **changes: Any) -> Dict[str, Any]:
        row = {**self.rows[key], **changes}
        self.store.put_workout(self.plan_id, row)
        self.rows[key] = row
        return row

    def reconcile(self) -> None:
        """The plan's `unknown` rows (and rows a crash left mid-request), once their thread has ended and the
        quarantine has passed: a create is adopted by its marker in the library, a schedule by the calendar."""
        live = live_labels()
        now = self.store.now()
        creates: List[str] = []
        for key, row in sorted(self.rows.items()):
            if not ps.key_ok(key):
                log.warning("plans: a stored workout row has an unexpected key; it is left as it is")
                continue
            if row["state"] in ("uploading", "scheduling"):
                row = self._save(key, state="unknown")
            if row["state"] != "unknown":
                continue
            if f"{self.plan_id}:{key}" in live or now - row["state_changed_at"] < QUARANTINE:
                continue
            day = row["date_local"].isoformat()
            wid = row.get("garmin_workout_id")
            if wid:
                entry = self._on_calendar(int(wid), day)
                if entry is not None:
                    self._save(key, state="scheduled", garmin_schedule_id=schedule_id_of(entry))
                else:
                    self._save(key, state="uploaded")
                continue
            creates.append(key)
        if creates:
            self._reconcile_creates(creates)

    def _want(self, key: str) -> str:
        return marker(self.tag, self.plan_id, key.split("~")[0], self.rows[key]["dto_hash"])

    def _reconcile_creates(self, keys: Sequence[str]) -> None:
        """Unknown uploads: adopted when the library holds a workout with the row's marker (which carries its dto
        hash) that no row owns; a workout owned by another row (a retired row's old workout with the same content,
        a deleted row's) is never adopted. Set back to pending (uploaded again) only when the whole library was
        read and no workout of it could be the row's; otherwise the row stays unknown and the next call checks
        again: a landed upload is never uploaded twice."""
        wanted = {self._want(k) for k in keys}

        def free(w: Mapping[str, Any]) -> Optional[int]:
            wid = _pos_int(w.get("workoutId"))
            return wid if wid is not None and wid not in self.our_ids else None

        def enough(items: List[Dict[str, Any]]) -> bool:
            return wanted <= {w.get("description") for w in items if free(w) is not None}

        try:
            library, complete = library_pages(
                lambda start, limit: self._read("garmin_unreadable", lambda: self.client.get_workouts(start, limit)),
                enough=enough,
            )
        except ReadFailed as exc:
            # The rows stay unknown; Garmin's 429 stops the call (no write after it).
            if exc.group == tool_errors.RATE_LIMITED:
                self.stop = "rate_limited"
            return
        # A workout listed without its description that could be ours (named as this server names its
        # workouts): whether it carries a row's marker cannot be told, so nothing is uploaded again.
        blind = any(
            "description" not in w and str(w.get("workoutName") or "").startswith("Coach ") and free(w) is not None
            for w in library
        )
        for key in keys:
            want = self._want(key)
            found = max(
                (wid for wid in (free(w) for w in library if w.get("description") == want) if wid is not None),
                default=None,
            )
            if found is not None:
                self.our_ids.add(found)
                self._save(key, state="uploaded", garmin_workout_id=found)
            elif complete and not blind:
                self._save(key, state="pending")
            else:
                log.info("plans: the workout library could not be read in full; an unknown upload stays unknown")

    # writes ---------------------------------------------------------------------------------------------------

    def _may_write(self) -> bool:
        if self.stop is not None:
            return False
        if self.writes >= self.max_writes or self.clock() - self.started > self.write_start_s:
            self.stop = "budget"
            return False
        return True

    def _write(self, label: str, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Tuple[str, Any]:
        """One write request: (outcome, answer) with outcome ok, never_sent, maybe, rejected, rate_limited, gone."""
        if self.last_write is not None:
            wait = SPACING_S - (self.clock() - self.last_write)
            if wait > 0:
                self.sleep(wait)
        self.writes += 1
        fn = self.raw.post if method == "POST" else self.raw.delete
        kwargs: Dict[str, Any] = {"timeout": REQUEST_TIMEOUT}
        if body is not None:
            kwargs["json"] = body
        status, value = run_request(fn, f"{self.plan_id}:{label}", self.join_s, "connectapi", path, **kwargs)
        self.last_write = self.clock()
        if status == "ok":
            return "ok", _json_of(value)
        if status == "running":
            return MAYBE, None
        outcome = classify(value)
        group = _group_of(value)
        _note_group(group)
        log.info("plans: a Garmin write failed (%s, %s)", type(value).__name__, outcome)
        if outcome == RATE:
            self.stop = "rate_limited"
        elif outcome == NEVER_SENT:
            self.stop = self.stop or "network"
        return outcome, None

    def create(self, op: Mapping[str, Any], version: int) -> None:
        key, day = str(op["key"]), str(op["date"])
        row = self.rows.get(key)
        if row is not None and row["state"] == "unknown":
            self.remaining += 1
            self.waiting = True
            return
        same = row is not None and row["dto_hash"] == op["dto_hash"] and row["date_local"].isoformat() == day
        if same and row is not None and row["state"] == "scheduled":
            return
        if row is not None and row.get("linked_activity_id") and row["date_local"] <= self.today:
            # Done (linked to an activity): the session is never written again, its workout never replaced.
            self.out["kept"].append(
                {
                    "key": key,
                    "date": row["date_local"].isoformat(),
                    "role": row["role"],
                    "reason": "linked to an activity",
                }
            )
            return
        if same and row is not None and row["state"] in ("unscheduling", "unscheduled", "deleting"):
            # The same session again while an earlier delete of it is unfinished: finish the delete first, then
            # write it anew (a row half deleted on Garmin is never adopted).
            self.delete({"op": "delete", "key": key, "workout_id": row.get("garmin_workout_id"), "reason": "readded"})
            row = self.rows.get(key)
            if row is None or row["state"] != "deleted":
                return  # delete() counted it as remaining (or failed)
        if same and row is not None and row["state"] == "deleted":
            # Deleted earlier (a later version dropped it, or --plan-cleanup): written again from scratch.
            row = self._save(key, state="pending", version=version, garmin_workout_id=None, garmin_schedule_id=None)
        if row is not None and not same:
            if row.get("garmin_workout_id") and row["state"] in ON_GARMIN:
                retired = retired_key(self.rows, key, row["dto_hash"])
                self.rows[retired] = {**row, "workout_key": retired}
                self.store.put_workout(self.plan_id, self.rows[retired])
            row = None
        if row is None:
            self.rows[key] = {
                "workout_key": key,
                "version": version,
                "date_local": dt.date.fromisoformat(day),
                "role": op["role"],
                "dto_hash": op["dto_hash"],
                "state": "pending",
                "garmin_workout_id": None,
                "garmin_schedule_id": None,
                "linked_activity_id": None,
            }
            row = self._save(key)
        if row["state"] in CREATE_STATES:
            if self._conflict(day, sc.sport_group((op["dto"].get("sportType") or {}).get("sportTypeKey"))):
                self._save(key, state="conflict")
                self.out["conflicts"].append({"key": key, "date": day})
                return
            if not self._may_write():
                self.remaining += 1
                return
            self._save(key, state="uploading")
            outcome, answer = self._write(key, "POST", "workout-service/workout", dict(op["dto"]))
            wid = _pos_int((answer or {}).get("workoutId")) if outcome == "ok" and isinstance(answer, dict) else None
            if outcome == "ok" and wid:
                self.our_ids.add(wid)
                row = self._save(key, state="uploaded", garmin_workout_id=wid)
            elif outcome == "ok" or outcome == MAYBE:
                self._save(key, state="unknown")
                self.stop = self.stop or "unknown"
                self.remaining += 1
                return
            elif outcome in (NEVER_SENT, RATE):
                self._save(key, state="pending")
                self.remaining += 1
                return
            else:
                self._save(key, state="failed")
                self.out["failed"].append({"key": key, "date": day})
                self.refused_create = True
                return
        if row["state"] == "uploaded":
            self._schedule(key, day)

    def _conflict(self, day: str, sport: str = "run") -> bool:
        """Another workout of the session's own sport (v4: a ride for a ride) on its day, not one of ours."""
        for e in self.entries:
            if str(e.get("scheduleDate") or "")[:10] != day or _pos_int(e.get("workoutId")) in self.our_ids:
                continue
            if sc.sport_group(e.get("workoutType")) == sport or (
                sport == "run" and str(e.get("workoutType") or "") == "running"
            ):
                return True
        return False

    def _schedule(self, key: str, day: str) -> None:
        row = self.rows[key]
        wid = int(row["garmin_workout_id"])
        entry = self._on_calendar(wid, day)
        if entry is not None:
            self._save(key, state="scheduled", garmin_schedule_id=schedule_id_of(entry))
            self.out["written"].append({"key": key, "date": day, "role": row["role"]})
            return
        if not self._may_write():
            self.remaining += 1
            return
        self._save(key, state="scheduling")
        outcome, answer = self._write(key, "POST", f"workout-service/schedule/{wid}", {"date": day})
        if outcome == "ok":
            self._save(key, state="scheduled", garmin_schedule_id=schedule_id_of(answer))
            self.out["written"].append({"key": key, "date": day, "role": row["role"]})
        elif outcome == MAYBE:
            self._save(key, state="unknown")
            self.stop = self.stop or "unknown"
            self.remaining += 1
        elif outcome in (NEVER_SENT, RATE):
            self._save(key, state="uploaded")
            self.remaining += 1
        else:
            self._save(key, state="uploaded")
            self.out["failed"].append({"key": key, "date": day})
            self.refused_create = True

    def delete(self, op: Mapping[str, Any]) -> None:
        key = str(op["key"])
        row = self.rows.get(key)
        if row is None or row["state"] in ("deleted", "pending", "conflict", "failed"):
            if row is not None and row["state"] == "pending" and not row.get("garmin_workout_id"):
                self._save(key, state="deleted")
            return
        if op.get("workout_id") is not None and row.get("garmin_workout_id") not in (None, op["workout_id"]):
            return
        item = {"key": key, "date": row["date_local"].isoformat(), "role": row["role"]}
        if not ps.key_ok(key):
            # A row whose key the store does not take (no release writes one): its state could not be stored, so
            # it is not touched; it counts as failed and the other deletes go on.
            log.warning("plans: a stored workout row has an unexpected key; its delete counts as failed")
            self.out["failed"].append(item)
            return
        if row.get("linked_activity_id"):
            self.out["kept"].append({**item, "reason": "linked to an activity"})
            return
        if row["date_local"] < self.today:
            self.out["kept"].append({**item, "reason": "in the past"})
            return
        if row["state"] == "unknown":
            self.remaining += 1
            self.waiting = True
            return
        wid = _pos_int(row.get("garmin_workout_id"))
        if wid is None:
            self._save(key, state="deleted")
            return
        if row["state"] in ("uploaded", "scheduled", "unscheduling"):
            # Unschedule every calendar entry of the workout first (its stored entry id and what the calendar shows
            # on its day; the calendar is read around that day when prepare() did not cover it): whether deleting
            # a workout also removes its entries is not verified. Calendar unreadable: no delete, the next call.
            entries = self._entries_of(wid, row["date_local"])
            if entries is None:
                self.remaining += 1
                return
            if any(schedule_id_of(e) is None for e in entries):
                self.out["failed"].append(item)  # an entry without its id cannot be unscheduled: keep the workout
                return
            sids = sorted(
                {
                    n
                    for n in [_pos_int(row.get("garmin_schedule_id"))] + [schedule_id_of(e) for e in entries]
                    if n is not None
                }
            )
            for sid in sids:
                if not self._may_write():
                    self.remaining += 1
                    return
                self._save(key, state="unscheduling", garmin_schedule_id=sid)
                outcome, _ = self._write(key, "DELETE", f"workout-service/schedule/{sid}")
                if outcome not in ("ok", GONE):
                    self._delete_failed(item, outcome)
                    return
                self.entries = [e for e in self.entries if schedule_id_of(e) != sid]
            row = self._save(key, state="unscheduled")
        if not self._may_write():
            self.remaining += 1
            return
        self._save(key, state="deleting")
        outcome, _ = self._write(key, "DELETE", f"workout-service/workout/{wid}")
        if outcome not in ("ok", GONE):
            self._delete_failed(item, outcome)
            return
        self._save(key, state="deleted")
        self.out["deleted"].append(item)
        if op.get("reason") == "replaced" and "~" in key:
            self.out["replaced"].append({"key": key.split("~")[0], "date": item["date"]})

    def _delete_failed(self, item: Dict[str, Any], outcome: str) -> None:
        # A delete is repeated safely (404 = gone): the row keeps unscheduling/deleting, the next call retries.
        if outcome == REJECTED:
            self.out["failed"].append(item)
        else:
            self.remaining += 1
            if outcome == MAYBE:
                self.stop = self.stop or "network"

    def _skipped(self, op: Mapping[str, Any]) -> Optional[str]:
        """skip_reason() for one op, from its date and the date of its row when that row is (or may be) on
        Garmin (a session moved off a day never takes that day's workout away)."""
        dates = [dt.date.fromisoformat(str(op["date"]))]
        row = self.rows.get(str(op["key"]))
        if row is not None and row["state"] in LIVE_ROW_STATES:
            dates.append(row["date_local"])
        return skip_reason(dates, self.today, self.issued_on, self.action)

    def run(self, ops: Sequence[Mapping[str, Any]], version: int) -> None:
        """The token's ops, and only those: a token never writes what its ops (and the confirmation) did not name.
        Every op is checked against today when it runs (skip_reason): a token resumed after midnight leaves the
        workout that became today's alone; it is reported in kept[]."""
        for op in ops:
            if self.stop is not None:
                self.remaining += 1
                continue
            reason = self._skipped(op)
            if reason is not None:
                self.out["kept"].append(
                    {
                        "key": str(op["key"]).split("~")[0],
                        "date": str(op["date"]),
                        "role": str(op["role"]),
                        "reason": reason,
                    }
                )
                continue
            if op["op"] == "create":
                self.create(op, version)
            else:
                self.delete(op)
        if self.action not in ("commit", "apply"):
            return
        # A retired row (key~hash) still on Garmin that the ops did not name (its old workout was unknown when the
        # token was issued) is not deleted by this token: the next plan_preview lists its delete, and the user
        # confirms it there. Reported in kept[].
        handled = {str(o["key"]) for o in ops if o["op"] == "delete"}
        for key, row in sorted(self.rows.items()):
            if (
                "~" not in key
                or key in handled
                or row["state"] not in ON_GARMIN
                or not row.get("garmin_workout_id")
                or row.get("linked_activity_id")
                or row["date_local"] < self.today
            ):
                continue
            self.out["kept"].append(
                {
                    "key": key.split("~")[0],
                    "date": row["date_local"].isoformat(),
                    "role": str(row["role"]),
                    "reason": REASON_RETIRED_KEPT,
                }
            )

    def status(self) -> str:
        if self.stop == "unknown":
            return "unknown"
        if self.remaining or self.stop is not None:
            return "partial"
        if self.action == "cancel" and self.out["failed"]:
            return "partial"  # a delete Garmin refused: the plan stays open, its workout on Garmin
        if self.refused_create:
            return "partial"  # an upload or a schedule Garmin refused: that day is not on the calendar
        return "done"
