"""MemoryPlanStore: the plan store in dicts, for the unit tests and the evals."""

from __future__ import annotations

import copy
import datetime as dt
import secrets
import threading
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import red_flag_days

from plan_store.base import (
    CLEANUP_STATES, DRAFT_DAYS, ENDED_DAYS, LIVE_STATES, META_ACCOUNT, META_INSTALL_TAG, META_MISMATCH, META_SALT,
    OPEN_STATUSES, PlanNotFound, STATUSES, TOKEN_DAYS, _account_or_none, _fp, _json, _profile, _small_version, _utcnow,
    _version_args, _version_race, check_plan_id, new_plan_id,
)  # fmt: skip
from plan_store.checks import (
    CHANGE_STATUSES, CLAIMABLE, LOCAL_STATE, PlanConflict, TOKEN_FIRST_USE, TOKEN_RESUME, _active_only, _activity_args,
    _activity_cutoff, _activity_given, _activity_row, _change_ids, _change_status, _check_given, _checked_changes,
    _date_arg, _day_args, _day_cutoff, _plan_status, _small_int, _token_args, _token_checked, _token_status,
    _workout_args, check_day_sessions, check_link, check_token, check_workout_key, fingerprint, merge_feedback,
    new_token, ops_digest, token_hash,
)  # fmt: skip


# --- in memory ------------------------------------------------------------------------------------------------


class MemoryPlanStore(red_flag_days.MemoryMarks):
    """The interface over dicts (tests, the evals). `clock` gives the time (UTC)."""

    def __init__(self, clock: Callable[[], dt.datetime] = _utcnow) -> None:
        self._lock = threading.RLock()
        self._clock = clock
        self.meta: Dict[str, str] = {}
        self.plans: Dict[str, Dict[str, Any]] = {}
        self.versions: Dict[Tuple[str, int], Dict[str, Any]] = {}
        self.workout_rows: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self.tokens: Dict[str, Dict[str, Any]] = {}
        self.feedback_rows: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self.day_feedback_rows: Dict[Tuple[str, dt.date], Dict[str, Any]] = {}
        self.activity_feedback_rows: Dict[Tuple[str, int], Dict[str, Any]] = {}
        self.changes: Dict[str, Dict[str, Any]] = {}
        self.is_ready = True

    def ready(self) -> bool:
        return self.is_ready

    def account_fp(self, profile_id: Any) -> str:
        pid = _profile(profile_id)
        with self._lock:
            salt = self.meta.setdefault(META_SALT, secrets.token_hex(32))
        return fingerprint(salt, pid)

    def install_tag(self) -> str:
        with self._lock:
            return self.meta.setdefault(META_INSTALL_TAG, secrets.token_hex(4))

    def save_preview(
        self, account_fp, plan_id, race_date, rules_version, inputs, body, content_hash, adopt=True, reopen_since=None
    ):
        """Store a preview as the plan's next version: (plan_id, version, stored new). The same content as the
        current version stores nothing. adopt False on an active plan: a proposed version, current_version
        stays (the same content as the latest proposed one stores nothing either). reopen_since (1.2.2, a
        fitness plan's next block: plan_tools passes it for a fitness plan only): a finished plan whose stored
        day (race_date: a fitness block's last day) is on or after it is a draft again, with this version as
        its current one; any other finished plan is no open plan, as before."""
        fp = _fp(account_fp)
        since = _date_arg(reopen_since, "reopen_since") if reopen_since is not None else None
        race_date, rules_version, content_hash = _version_args(race_date, rules_version, content_hash)
        inputs, body = _json(inputs, "inputs"), _json(body, "body")
        check_day_sessions(body)
        now = self._clock()
        with self._lock:
            if plan_id is None:
                pid = new_plan_id()
                self.plans[pid] = {
                    "plan_id": pid,
                    "account_fp": fp,
                    "status": "draft",
                    "current_version": 0,
                    "race_date": race_date,
                    "created_at": now,
                    "updated_at": now,
                    "activated_at": None,
                    "ended_at": None,
                }
            else:
                pid = check_plan_id(plan_id)
                row = self.plans.get(pid)
                again = (
                    row is not None and since is not None and row["status"] == "finished" and row["race_date"] >= since
                )
                if row is None or row["account_fp"] != fp or not (row["status"] in OPEN_STATUSES or again):
                    raise PlanNotFound("plans: no open plan with this id for this Garmin account")
                if again:
                    row.update(status="draft", ended_at=None)
                cur = self.versions.get((pid, row["current_version"]))
                if cur is not None and cur["content_hash"] == content_hash:
                    row["updated_at"] = now  # a draft in use is not dropped by the 30-day retention
                    if "basis" in body and "basis" not in cur["body"]:
                        cur["body"]["basis"] = body["basis"]  # a plan stored before plan_basis gets it once
                    return pid, row["current_version"], False
            row = self.plans[pid]
            latest = max((v for p, v in self.versions if p == pid), default=0)
            propose = not adopt and row["status"] == "active"
            if (
                propose
                and latest > row["current_version"]
                and self.versions[(pid, latest)]["content_hash"] == content_hash
            ):
                row["updated_at"] = now
                return pid, latest, False
            version = latest + 1
            self.versions[(pid, version)] = {
                "plan_id": pid,
                "version": version,
                "rules_version": rules_version,
                "inputs": inputs,
                "body": body,
                "content_hash": content_hash,
                "created_at": now,
            }
            if propose:
                row.update(updated_at=now)
            else:
                row.update(current_version=version, race_date=race_date, updated_at=now)
            return pid, version, True

    def adopt_version(self, plan_id, version):
        """Make a stored version newer than the current one the active plan's current version (the user agreed
        to it); True when it moved. An older or the current version, or a plan that is not active, changes
        nothing (False); an unknown version raises PlanNotFound."""
        pid = check_plan_id(plan_id)
        version = _small_version(version)
        now = self._clock()
        with self._lock:
            row = self.plans.get(pid)
            v = self.versions.get((pid, version))
            if row is None or v is None:
                raise PlanNotFound("plans: no such plan version")
            if row["status"] != "active" or version <= row["current_version"]:
                return False
            row.update(current_version=version, race_date=_version_race(v, row["race_date"]), updated_at=now)
            return True

    def history_account(self):
        with self._lock:
            if self.meta.get(META_MISMATCH) == "yes":
                return None
            return _account_or_none(self.meta.get(META_ACCOUNT))

    def get_plan(self, account_fp, plan_id=None):
        fp = _fp(account_fp)
        with self._lock:
            if plan_id is not None:
                row = self.plans.get(check_plan_id(plan_id))
                if row is not None and row["account_fp"] != fp:
                    row = None
            else:
                rows = [r for r in self.plans.values() if r["status"] in OPEN_STATUSES and r["account_fp"] == fp]
                rows.sort(key=lambda r: (r["status"] == "active", r["updated_at"], r["plan_id"]), reverse=True)
                row = rows[0] if rows else None
            if row is None:
                return None
            out = copy.deepcopy(row)
            out["version_row"] = copy.deepcopy(self.versions.get((row["plan_id"], row["current_version"])))
            out["latest_version"] = max(
                (v for p, v in self.versions if p == row["plan_id"]), default=row["current_version"]
            )
            return out

    def workouts(self, plan_id):
        pid = check_plan_id(plan_id)
        with self._lock:
            rows = [copy.deepcopy(r) for (p, _k), r in self.workout_rows.items() if p == pid]
        return sorted(rows, key=lambda r: (r["date_local"], r["workout_key"]))

    def live_workouts(self, on_or_after=None):
        """Rows in LIVE_STATES; with `on_or_after`, the rows --plan-cleanup deletes: CLEANUP_STATES with a
        Garmin id, not linked to an activity, dated that day or later."""
        with self._lock:
            if on_or_after is None:
                return sum(1 for r in self.workout_rows.values() if r["state"] in LIVE_STATES)
            day = _date_arg(on_or_after, "on_or_after")
            return sum(
                1
                for r in self.workout_rows.values()
                if r["state"] in CLEANUP_STATES
                and r.get("garmin_workout_id")
                and not r.get("linked_activity_id")
                and r["date_local"] >= day
            )

    def retention(self, now=None, *, conn=None):
        now = now or self._clock()
        with self._lock:
            gone = [
                pid
                for pid, r in self.plans.items()
                if (r["status"] == "draft" and r["updated_at"] < now - dt.timedelta(days=DRAFT_DAYS))
                or (
                    r["status"] in ("cancelled", "finished")
                    and (r["ended_at"] or r["updated_at"]) < now - dt.timedelta(days=ENDED_DAYS)
                )
            ]
            for pid in gone:
                self._delete_plan(pid)
            tokens = [h for h, t in self.tokens.items() if t["expires_at"] < now - dt.timedelta(days=TOKEN_DAYS)]
            for h in tokens:
                del self.tokens[h]
            days = [k for k in self.day_feedback_rows if k[1] < _day_cutoff(now)]
            for k in days:
                del self.day_feedback_rows[k]
            acts = [
                k
                for k, r in self.activity_feedback_rows.items()
                if (r["day"] or r["created_at"].date()) < _activity_cutoff(now)
            ]
            for ka in acts:
                del self.activity_feedback_rows[ka]
            self._prune_red_flags(now.date())
        return {"plans": len(gone), "tokens": len(tokens), "day_feedback": len(days), "activity_feedback": len(acts)}

    def _delete_plan(self, pid: str) -> None:
        self.plans.pop(pid, None)
        for table in (self.versions, self.workout_rows, self.feedback_rows):
            for key in [k for k in table if k[0] == pid]:
                del table[key]  # type: ignore[arg-type]  # each key comes from its own table
        for table2 in (self.tokens, self.changes):
            for key2 in [k for k, v in table2.items() if v.get("plan_id") == pid]:
                del table2[key2]

    def set_status(self, plan_id: str, status: str) -> None:
        """Tests and later stages: move a plan to another status (validated)."""
        if status not in STATUSES:
            raise ValueError("plans: unknown status")
        now = self._clock()
        with self._lock:
            row = self.plans[check_plan_id(plan_id)]
            row.update(status=status, updated_at=now)
            if status in ("cancelled", "finished"):
                row["ended_at"] = now

    # --- Stage 3: tracking links and feedback ---

    def tracked_plan(self, account_fp):
        """The plan tracking, the status reports, log_feedback and plan_review_week follow: the account's active
        plan, or None while it has none (a draft is never tracked; get_plan(account_fp) still gives it)."""
        return _active_only(self.get_plan(account_fp))

    def save_links(self, plan_id, version, links, checked_at=None):
        """Upsert each session's link (check_link items). A session without a row gets a LOCAL_STATE row; a
        row Garmin writes made keeps its date, role and state, and only its link columns change."""
        pid = check_plan_id(plan_id)
        version = _small_int(version, 1, 1_000_000, "version")
        items = [check_link(link) for link in links]
        now = checked_at or self._clock()
        with self._lock:
            if pid not in self.plans:
                raise PlanNotFound("plans: no plan with this id")
            for item in items:
                row = self.workout_rows.get((pid, item["workout_key"]))
                if row is None:
                    row = {
                        "plan_id": pid,
                        "workout_key": item["workout_key"],
                        "version": version,
                        "date_local": item["date_local"],
                        "role": item["role"],
                        "dto_hash": item["dto_hash"],
                        "state": LOCAL_STATE,
                        "garmin_workout_id": None,
                        "garmin_schedule_id": None,
                        "state_changed_at": now,
                    }
                    self.workout_rows[(pid, item["workout_key"])] = row
                elif row["state"] == LOCAL_STATE:
                    row.update(
                        version=version, date_local=item["date_local"], role=item["role"], dto_hash=item["dto_hash"]
                    )
                row.update(
                    linked_activity_id=item["linked_activity_id"], link_status=item["link_status"], link_checked_at=now
                )
        return len(items)

    def save_feedback(self, plan_id, workout_key, rpe=None, pain=None, pain_location=None, sharp=None):
        """Upsert one session's feedback: the fields given (not None) replace the stored ones, the others stay
        (merge_feedback); True when it is new."""
        pid, key = check_plan_id(plan_id), check_workout_key(workout_key)
        now = self._clock()
        with self._lock:
            if pid not in self.plans:
                raise PlanNotFound("plans: no plan with this id")
            old = self.feedback_rows.get((pid, key))
            rpe, pain, location, sharp = merge_feedback(old, rpe, pain, pain_location, sharp)
            self.feedback_rows[(pid, key)] = {
                "plan_id": pid,
                "workout_key": key,
                "rpe": rpe,
                "pain": pain,
                "pain_location": location,
                "sharp": sharp,
                "created_at": old["created_at"] if old else now,
                "updated_at": now,
            }
        return old is None

    def links(self, plan_id):
        """The plan's workout rows with their link columns and Garmin workout id."""
        return self.workouts(plan_id)

    def feedback(self, plan_id):
        pid = check_plan_id(plan_id)
        with self._lock:
            rows = [copy.deepcopy(r) for (p, _k), r in self.feedback_rows.items() if p == pid]
        return sorted(rows, key=lambda r: r["workout_key"])

    # --- 1.2.5: feedback by date (no plan) ---

    def save_day_feedback(self, account_fp, day, rpe=None, pain=None, pain_location=None, sharp=None):
        """Upsert the account's feedback of one local date, merged like a session's (merge_feedback); True when
        it is new."""
        fp, day = _day_args(account_fp, day)
        _check_given(rpe, pain, pain_location, sharp)
        now = self._clock()
        with self._lock:
            old = self.day_feedback_rows.get((fp, day))
            rpe, pain, location, sharp = merge_feedback(old, rpe, pain, pain_location, sharp)
            self.day_feedback_rows[(fp, day)] = {
                "day": day,
                "rpe": rpe,
                "pain": pain,
                "pain_location": location,
                "sharp": sharp,
                "created_at": old["created_at"] if old else now,
                "updated_at": now,
            }
        return old is None

    def day_feedback(self, account_fp, date_from, date_to):
        """The account's feedback by date from date_from to date_to (both included), by date."""
        fp, first, last = _fp(account_fp), _date_arg(date_from, "date_from"), _date_arg(date_to, "date_to")
        with self._lock:
            rows = [copy.deepcopy(r) for (f, d), r in self.day_feedback_rows.items() if f == fp and first <= d <= last]
        return sorted(rows, key=lambda r: r["day"])

    def clear_day_feedback(self, account_fp, day):
        """Remove the account's feedback of one date; True when there was one."""
        fp, day = _day_args(account_fp, day)
        with self._lock:
            return self.day_feedback_rows.pop((fp, day), None) is not None

    # --- 1.4.0: feedback per activity (ACTIVITY_FEEDBACK=on) ---

    def save_activity_feedback(self, account_fp, activity_id, facts, rpe=None, equipment=None, lengths_override=None):
        """Upsert the account's feedback of one Garmin activity: the values given over the stored ones, Garmin's
        facts of this call. (True when it is new, the row now stored)."""
        fp, aid = _activity_args(account_fp, activity_id)
        given = _activity_given(rpe, equipment, lengths_override)
        now = self._clock()
        with self._lock:
            old = self.activity_feedback_rows.get((fp, aid))
            row = _activity_row(old, facts, given, aid)
            row.update(created_at=old["created_at"] if old else now, updated_at=now)
            self.activity_feedback_rows[(fp, aid)] = row
            return old is None, copy.deepcopy(row)

    def activity_feedback(self, account_fp, activity_id):
        """The account's feedback of one activity (activity_feedback.KEYS), or None."""
        fp, aid = _activity_args(account_fp, activity_id)
        with self._lock:
            row = self.activity_feedback_rows.get((fp, aid))
            return copy.deepcopy(row) if row is not None else None

    def activity_rpe_history(self, account_fp, sport, band, date_from, date_to):
        """The account's activity feedback of one sport and band from date_from to date_to (both included),
        newest first."""
        import activity_feedback as af

        fp, first, last = _fp(account_fp), _date_arg(date_from, "date_from"), _date_arg(date_to, "date_to")
        with self._lock:
            rows = [
                copy.deepcopy(r)
                for (f, _a), r in self.activity_feedback_rows.items()
                if f == fp and r["sport"] == sport and r["band"] == band and r["day"] and first <= r["day"] <= last
            ]
        return af.sort_history(rows)

    def clear_activity_feedback(self, account_fp, activity_id):
        """Remove the account's feedback of one activity; True when there was one."""
        fp, aid = _activity_args(account_fp, activity_id)
        with self._lock:
            return self.activity_feedback_rows.pop((fp, aid), None) is not None

    # --- Stage 4: weekly changes ---

    def save_changes(self, plan_id, week_start, changes):
        """Store one week's proposals: a new change is proposed, a proposed one is updated, an approved or
        applied one keeps what it had; a proposed change of that week that is not proposed again is removed.
        Returns the week's changes as stored."""
        pid, week = check_plan_id(plan_id), _date_arg(week_start, "week_start")
        items = _checked_changes(changes)
        now = self._clock()
        with self._lock:
            if pid not in self.plans:
                raise PlanNotFound("plans: no plan with this id")
            ids = {i["change_id"] for i in items}
            for cid in [
                k
                for k, r in self.changes.items()
                if r["plan_id"] == pid and r["week_start"] == week and r["status"] == "proposed" and k not in ids
            ]:
                del self.changes[cid]
            for item in items:
                old = self.changes.get(item["change_id"])
                if old is not None and (old["plan_id"] != pid or old["status"] != "proposed"):
                    continue
                self.changes[item["change_id"]] = {
                    **item,
                    "plan_id": pid,
                    "week_start": week,
                    "status": "proposed",
                    "created_at": old["created_at"] if old else now,
                    "updated_at": now,
                }
        return self.changes_of(pid, week_start=week)

    def changes_of(self, plan_id, change_ids=None, week_start=None):
        """The plan's changes (only those ids, only that week when given), by week and id."""
        pid = check_plan_id(plan_id)
        wanted = set(_change_ids(change_ids)) if change_ids is not None else None
        week = _date_arg(week_start, "week_start") if week_start is not None else None
        with self._lock:
            rows = [
                copy.deepcopy(r)
                for r in self.changes.values()
                if r["plan_id"] == pid
                and (wanted is None or r["change_id"] in wanted)
                and (week is None or r["week_start"] == week)
            ]
        return sorted(rows, key=lambda r: (r["week_start"], r["change_id"]))

    def set_change_status(self, plan_id, change_ids, status):
        """Move changes forward (proposed -> approved -> applied; never back). Returns how many moved."""
        pid, ids, status = check_plan_id(plan_id), _change_ids(change_ids), _change_status(status)
        rank = CHANGE_STATUSES.index(status)
        now, moved = self._clock(), 0
        with self._lock:
            for cid in ids:
                row = self.changes.get(cid)
                if row is not None and row["plan_id"] == pid and CHANGE_STATUSES.index(row["status"]) < rank:
                    row.update(status=status, updated_at=now)
                    moved += 1
        return moved

    # --- Stage 2: tokens and the plan's workouts on Garmin ---------------------------------------------------

    def now(self) -> dt.datetime:
        return self._clock()

    def issue_token(self, plan_id: str, version: int, action: str, ops: Dict[str, Any]) -> Tuple[str, dt.datetime]:
        pid, version, action, ops = _token_args(plan_id, version, action, ops)
        token = new_token(action)
        now = self._clock()
        with self._lock:
            if pid not in self.plans:
                raise PlanNotFound("plans: no plan with this id")
            self.tokens[token_hash(token)] = {
                "token_hash": token_hash(token),
                "plan_id": pid,
                "version": version,
                "action": action,
                "ops": ops,
                "ops_hash": ops_digest(ops),
                "status": "issued",
                "result": None,
                "created_at": now,
                "expires_at": now + TOKEN_FIRST_USE,
                "first_used_at": None,
                "done_at": None,
            }
        return token, now + TOKEN_FIRST_USE

    def token_row(self, token: str, plan_id: str, action: str) -> Dict[str, Any]:
        h, pid = token_hash(check_token(token, action)), check_plan_id(plan_id)
        with self._lock:
            row = copy.deepcopy(self.tokens.get(h))
        return _token_checked(row, pid, action, self._clock())

    def claim_token(self, token: str) -> bool:
        """Mark the token running (its first use starts the resume window). False, and nothing changes, when
        the token is no longer CLAIMABLE: another call finished it meanwhile."""
        h, now = token_hash(check_token(token)), self._clock()
        with self._lock:
            row = self.tokens[h]
            if row["status"] not in CLAIMABLE:
                return False
            first = row["first_used_at"] or now
            row.update(status="running", first_used_at=first, expires_at=first + TOKEN_RESUME)
            return True

    def finish_token(self, token: str, status: str, result: Dict[str, Any]) -> None:
        h, status, result, now = (
            token_hash(check_token(token)),
            _token_status(status),
            _json(result, "result"),
            self._clock(),
        )
        with self._lock:
            self.tokens[h].update(status=status, result=result, done_at=now if status == "done" else None)

    def write_rows(self, plan_id: str) -> List[Dict[str, Any]]:
        pid = check_plan_id(plan_id)
        with self._lock:
            rows = [copy.deepcopy(r) for (p, _k), r in self.workout_rows.items() if p == pid]
        return sorted(rows, key=lambda r: (r["date_local"], r["workout_key"]))

    def all_write_rows(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = [copy.deepcopy(r) for r in self.workout_rows.values()]
        return sorted(rows, key=lambda r: (r["plan_id"], r["date_local"], r["workout_key"]))

    def put_workout(self, plan_id: str, row: Mapping[str, Any]) -> None:
        pid, clean = check_plan_id(plan_id), _workout_args(row)
        now = self._clock()
        with self._lock:
            if pid not in self.plans:
                raise PlanNotFound("plans: no plan with this id")
            old = self.workout_rows.get((pid, clean["workout_key"])) or {
                "linked_activity_id": None,
                "link_status": None,
                "link_checked_at": None,
            }
            self.workout_rows[(pid, clean["workout_key"])] = {**old, **clean, "plan_id": pid, "state_changed_at": now}

    def finish_past(self, today, account_fp=None):
        """Active plans (of `account_fp`, or all) whose race date is before `today` become finished; their
        number."""
        day = _date_arg(today, "today")
        fp = _fp(account_fp) if account_fp is not None else None
        now = self._clock()
        with self._lock:
            done = [
                r
                for r in self.plans.values()
                if r["status"] == "active" and r["race_date"] < day and (fp is None or r["account_fp"] == fp)
            ]
            for r in done:
                r.update(status="finished", updated_at=now, ended_at=now)
        return len(done)

    def move_plan(self, plan_id: str, status: str, today: Optional[dt.date] = None) -> None:
        pid, status = check_plan_id(plan_id), _plan_status(status)
        now = self._clock()
        with self._lock:
            row = self.plans.get(pid)
            if row is None:
                raise PlanNotFound("plans: no plan with this id")
            if status == "active" and row["status"] != "active":
                if today is not None:
                    self.finish_past(today, row["account_fp"])
                if any(r["status"] == "active" and r["account_fp"] == row["account_fp"] for r in self.plans.values()):
                    raise PlanConflict("plans: another plan of this account is active")
                row["activated_at"] = now
            row.update(status=status, updated_at=now)
            if status in ("cancelled", "finished"):
                row["ended_at"] = now
