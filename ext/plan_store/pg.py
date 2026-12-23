"""PgPlanStore: the plan store in Postgres (psycopg 3, imported only when a store is created), and
for_history_store."""

from __future__ import annotations

import datetime as dt
import json
import secrets
from typing import Any, Dict, List, Mapping, Optional, Tuple

import pg_store
import red_flag_days

from plan_store.base import (
    ACTIVITY_LOCK_CLASS, CLEANUP_STATES, DRAFT_DAYS, ENDED_DAYS, LIVE_STATES, LOG, META_ACCOUNT, META_INSTALL_TAG,
    META_MISMATCH, META_SALT, OPEN_STATUSES, PlanNotFound, PlanStore, SCHEMA, StoreError, TOKEN_DAYS, _account_or_none,
    _fp, _json, _profile, _small_version, _utcnow, _version_args, _version_race, check_plan_id, new_plan_id,
)  # fmt: skip
from plan_store.checks import (
    CHANGE_STATUSES, CLAIMABLE, DAY_FEEDBACK_KEYS, LOCAL_STATE, PlanConflict, TOKEN_FIRST_USE, TOKEN_RESUME,
    _active_only, _activity_args, _activity_cutoff, _activity_given, _activity_row, _change_ids, _change_status,
    _check_given, _checked_changes, _date_arg, _day_args, _day_cutoff, _plan_status, _small_int, _token_args,
    _token_checked, _token_status, _workout_args, check_day_sessions, check_link, check_token, check_workout_key,
    fingerprint, merge_feedback, new_token, ops_digest, token_hash,
)  # fmt: skip


# --- Postgres ---------------------------------------------------------------------------------------------------


def _psycopg() -> Tuple[Any, Any]:
    try:
        import psycopg
        from psycopg.types.json import Jsonb
    except ImportError:  # pragma: no cover - only with HISTORY_SEARCH=on and no history deps
        raise StoreError("plans: psycopg is not installed (build the image with HISTORY=1)") from None
    return psycopg, Jsonb


class PgPlanStore(red_flag_days.PgMarks, pg_store.PgStore):
    """PlanStore on Postgres (psycopg 3); the tables come from history_store's migrations (003). The connection,
    _rows and _meta_setdefault are pg_store.PgStore's."""

    SCHEMA = SCHEMA
    APPLICATION_NAME = "coach-mcp-plans"
    TEXT_CONNECT = "plans: cannot connect to the database"
    TEXT_ERROR = "plans: database error"
    LOG = LOG
    ERROR = StoreError

    def __init__(self, dsn: str) -> None:
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValueError("plans: DATABASE_URL is empty")
        self._dsn = dsn
        self._psycopg, self._Jsonb = _psycopg()

    def __repr__(self) -> str:  # never the URL
        return "PgPlanStore()"

    def ready(self) -> bool:
        with self.transaction() as c:
            return self._rows(c, "SELECT to_regclass(%s)", (f"{SCHEMA}.plans",))[0][0] is not None

    def account_fp(self, profile_id: Any) -> str:
        pid = _profile(profile_id)
        with self.transaction() as c:
            salt = self._meta_setdefault(c, META_SALT, secrets.token_hex(32))
        return fingerprint(salt, pid)

    def install_tag(self) -> str:
        with self.transaction() as c:
            return self._meta_setdefault(c, META_INSTALL_TAG, secrets.token_hex(4))

    def save_preview(
        self, account_fp, plan_id, race_date, rules_version, inputs, body, content_hash, adopt=True, reopen_since=None
    ):
        fp = _fp(account_fp)
        since = _date_arg(reopen_since, "reopen_since") if reopen_since is not None else None
        race_date, rules_version, content_hash = _version_args(race_date, rules_version, content_hash)
        inputs, body = _json(inputs, "inputs"), _json(body, "body")
        check_day_sessions(body)
        with self.transaction() as c:
            status = "draft"
            if plan_id is None:
                pid = new_plan_id()
                self._rows(
                    c,
                    f"INSERT INTO {SCHEMA}.plans (plan_id, account_fp, status, current_version, race_date) "
                    "VALUES (%s, %s, 'draft', 0, %s)",
                    (pid, fp, race_date),
                )
                current = 0
            else:
                pid = check_plan_id(plan_id)
                rows = self._rows(
                    c,
                    f"SELECT current_version, status, race_date FROM {SCHEMA}.plans WHERE "
                    "plan_id = %s AND account_fp = %s AND status = ANY(%s) FOR UPDATE",
                    (pid, fp, list(OPEN_STATUSES) + (["finished"] if since is not None else [])),
                )
                if rows and str(rows[0][1]) == "finished" and not (since is not None and rows[0][2] >= since):
                    rows = []
                if not rows:
                    raise PlanNotFound("plans: no open plan with this id for this Garmin account")
                current, status = int(rows[0][0]), str(rows[0][1])
                if status == "finished":  # a fitness plan's next block (reopen_since): a draft again
                    self._rows(
                        c, f"UPDATE {SCHEMA}.plans SET status = 'draft', ended_at = NULL WHERE plan_id = %s", (pid,)
                    )
                    status = "draft"
                same = self._rows(
                    c,
                    f"SELECT 1 FROM {SCHEMA}.plan_versions WHERE plan_id = %s AND version = %s AND content_hash = %s",
                    (pid, current, content_hash),
                )
                if same:  # a draft in use is not dropped by the 30-day retention
                    self._rows(c, f"UPDATE {SCHEMA}.plans SET updated_at = now() WHERE plan_id = %s", (pid,))
                    if "basis" in body:  # a plan stored before plan_basis gets it once (same version, same hash)
                        self._rows(
                            c,
                            f"UPDATE {SCHEMA}.plan_versions SET body = jsonb_set(body, '{{basis}}', %s) "
                            "WHERE plan_id = %s AND version = %s AND body -> 'basis' IS NULL",
                            (self._Jsonb(body["basis"]), pid, current),
                        )
                    return pid, current, False
            got = self._rows(
                c,
                f"SELECT version, content_hash FROM {SCHEMA}.plan_versions WHERE plan_id = %s "
                "ORDER BY version DESC LIMIT 1",
                (pid,),
            )
            latest = int(got[0][0]) if got else 0
            propose = not adopt and status == "active"
            if propose and latest > current and got and got[0][1] == content_hash:
                self._rows(c, f"UPDATE {SCHEMA}.plans SET updated_at = now() WHERE plan_id = %s", (pid,))
                return pid, latest, False
            version = latest + 1
            self._rows(
                c,
                f"INSERT INTO {SCHEMA}.plan_versions (plan_id, version, rules_version, inputs, body, "
                "content_hash) VALUES (%s, %s, %s, %s, %s, %s)",
                (pid, version, rules_version, self._Jsonb(inputs), self._Jsonb(body), content_hash),
            )
            if propose:  # a proposed version: the active plan keeps the version the user agreed to
                self._rows(c, f"UPDATE {SCHEMA}.plans SET updated_at = now() WHERE plan_id = %s", (pid,))
            else:
                self._rows(
                    c,
                    f"UPDATE {SCHEMA}.plans SET current_version = %s, race_date = %s, updated_at = now() "
                    "WHERE plan_id = %s",
                    (version, race_date, pid),
                )
        return pid, version, True

    def adopt_version(self, plan_id, version):
        pid = check_plan_id(plan_id)
        version = _small_version(version)
        with self.transaction() as c:
            rows = self._rows(
                c,
                f"SELECT current_version, status, race_date FROM {SCHEMA}.plans WHERE plan_id = %s FOR UPDATE",
                (pid,),
            )
            v = self._rows(
                c, f"SELECT inputs FROM {SCHEMA}.plan_versions WHERE plan_id = %s AND version = %s", (pid, version)
            )
            if not rows or not v:
                raise PlanNotFound("plans: no such plan version")
            current, status, race = int(rows[0][0]), str(rows[0][1]), rows[0][2]
            if status != "active" or version <= current:
                return False
            self._rows(
                c,
                f"UPDATE {SCHEMA}.plans SET current_version = %s, race_date = %s, updated_at = now() "
                "WHERE plan_id = %s",
                (version, _version_race({"inputs": _loads(v[0][0])}, race), pid),
            )
        return True

    _PLAN_COLS = (
        "plan_id, account_fp, status, current_version, race_date, created_at, updated_at, activated_at, ended_at"
    )

    def history_account(self):
        with self.transaction() as c:
            rows = self._rows(
                c, f"SELECT key, value FROM {SCHEMA}.meta WHERE key = ANY(%s)", ([META_ACCOUNT, META_MISMATCH],)
            )
        meta = {str(k): str(v) for k, v in rows}
        if meta.get(META_MISMATCH) == "yes":
            return None
        return _account_or_none(meta.get(META_ACCOUNT))

    def get_plan(self, account_fp, plan_id=None):
        fp = _fp(account_fp)
        with self.transaction() as c:
            if plan_id is not None:
                rows = self._rows(
                    c,
                    f"SELECT {self._PLAN_COLS} FROM {SCHEMA}.plans WHERE plan_id = %s AND account_fp = %s",
                    (check_plan_id(plan_id), fp),
                )
            else:
                rows = self._rows(
                    c,
                    f"SELECT {self._PLAN_COLS} FROM {SCHEMA}.plans WHERE status = ANY(%s) "
                    "AND account_fp = %s "
                    "ORDER BY status = 'active' DESC, updated_at DESC, plan_id DESC LIMIT 1",
                    (list(OPEN_STATUSES), fp),
                )
            if not rows:
                return None
            out = dict(zip(self._PLAN_COLS.split(", "), rows[0]))
            v = self._rows(
                c,
                f"SELECT version, rules_version, inputs, body, content_hash, created_at FROM "
                f"{SCHEMA}.plan_versions WHERE plan_id = %s AND version = %s",
                (out["plan_id"], out["current_version"]),
            )
            top = self._rows(
                c, f"SELECT max(version) FROM {SCHEMA}.plan_versions WHERE plan_id = %s", (out["plan_id"],)
            )
        out["latest_version"] = int(top[0][0]) if top and top[0][0] is not None else out["current_version"]
        out["version_row"] = None
        if v:
            r = v[0]
            out["version_row"] = {
                "plan_id": out["plan_id"],
                "version": r[0],
                "rules_version": r[1],
                "inputs": _loads(r[2]),
                "body": _loads(r[3]),
                "content_hash": r[4],
                "created_at": r[5],
            }
        return out

    def workouts(self, plan_id):
        sql = (
            f"SELECT workout_key, version, date_local, role, dto_hash, state, link_status, link_checked_at "
            f"FROM {SCHEMA}.plan_workouts WHERE plan_id = %s ORDER BY date_local, workout_key"
        )
        with self.transaction() as c:
            rows = self._rows(c, sql, (check_plan_id(plan_id),))
        keys = ("workout_key", "version", "date_local", "role", "dto_hash", "state", "link_status", "link_checked_at")
        return [dict(zip(keys, r)) for r in rows]

    def live_workouts(self, on_or_after=None):
        with self.transaction() as c:
            if on_or_after is None:
                return int(
                    self._rows(
                        c, f"SELECT count(*) FROM {SCHEMA}.plan_workouts WHERE state = ANY(%s)", (list(LIVE_STATES),)
                    )[0][0]
                )
            day = _date_arg(on_or_after, "on_or_after")
            return int(
                self._rows(
                    c,
                    f"SELECT count(*) FROM {SCHEMA}.plan_workouts WHERE state = ANY(%s) AND garmin_workout_id IS "
                    "NOT NULL AND linked_activity_id IS NULL AND date_local >= %s",
                    (list(CLEANUP_STATES), day),
                )[0][0]
            )

    def retention(self, now=None, *, conn=None):
        now = now or _utcnow()
        with self._use(conn) as c:
            plans = self._rows(
                c,
                f"DELETE FROM {SCHEMA}.plans WHERE (status = 'draft' AND updated_at < %s) OR "
                "(status IN ('cancelled', 'finished') AND coalesce(ended_at, updated_at) < %s) RETURNING 1",
                (now - dt.timedelta(days=DRAFT_DAYS), now - dt.timedelta(days=ENDED_DAYS)),
            )
            tokens = self._rows(
                c,
                f"DELETE FROM {SCHEMA}.plan_tokens WHERE expires_at < %s RETURNING 1",
                (now - dt.timedelta(days=TOKEN_DAYS),),
            )
            days = self._rows(c, f"DELETE FROM {SCHEMA}.day_feedback WHERE day < %s RETURNING 1", (_day_cutoff(now),))
            acts = self._rows(
                c,
                f"DELETE FROM {SCHEMA}.activity_feedback WHERE coalesce(day, created_at::date) < %s RETURNING 1",
                (_activity_cutoff(now),),
            )
            self._prune_red_flags(c, now.date())
        if plans or tokens or days or acts:
            LOG.info(
                "plans: retention removed %d plan(s), %d token(s), %d day(s) of feedback by date and %d activity "
                "feedback record(s)",
                len(plans),
                len(tokens),
                len(days),
                len(acts),
            )
        return {"plans": len(plans), "tokens": len(tokens), "day_feedback": len(days), "activity_feedback": len(acts)}

    # --- Stage 2: tokens and the plan's workouts on Garmin ---------------------------------------------------
    # Times come from Python (now()), like MemoryPlanStore's clock, so a token's windows read the same on both.

    def now(self) -> dt.datetime:
        return _utcnow()

    _TOKEN_COLS = (
        "token_hash, plan_id, version, action, ops, ops_hash, status, result, created_at, expires_at, "
        "first_used_at, done_at"
    )

    def issue_token(self, plan_id: str, version: int, action: str, ops: Dict[str, Any]) -> Tuple[str, dt.datetime]:
        pid, version, action, ops = _token_args(plan_id, version, action, ops)
        token, now = new_token(action), _utcnow()
        with self.transaction() as c:
            if not self._rows(c, f"SELECT 1 FROM {SCHEMA}.plans WHERE plan_id = %s", (pid,)):
                raise PlanNotFound("plans: no plan with this id")
            self._rows(
                c,
                f"INSERT INTO {SCHEMA}.plan_tokens (token_hash, plan_id, version, action, ops, ops_hash, "
                "status, created_at, expires_at) VALUES (%s, %s, %s, %s, %s, %s, 'issued', %s, %s)",
                (
                    token_hash(token),
                    pid,
                    version,
                    action,
                    self._Jsonb(ops),
                    ops_digest(ops),
                    now,
                    now + TOKEN_FIRST_USE,
                ),
            )
        return token, now + TOKEN_FIRST_USE

    def token_row(self, token: str, plan_id: str, action: str) -> Dict[str, Any]:
        h, pid = token_hash(check_token(token, action)), check_plan_id(plan_id)
        with self.transaction() as c:
            rows = self._rows(c, f"SELECT {self._TOKEN_COLS} FROM {SCHEMA}.plan_tokens WHERE token_hash = %s", (h,))
        row = dict(zip(self._TOKEN_COLS.split(", "), rows[0])) if rows else None
        if row is not None:
            row["ops"], row["result"] = _loads(row["ops"]), _loads(row["result"])
        return _token_checked(row, pid, action, _utcnow())

    def claim_token(self, token: str) -> bool:
        h, now = token_hash(check_token(token)), _utcnow()
        with self.transaction() as c:
            return bool(
                self._rows(
                    c,
                    f"UPDATE {SCHEMA}.plan_tokens SET status = 'running', first_used_at = "
                    "coalesce(first_used_at, %s), expires_at = coalesce(first_used_at, %s) + %s "
                    "WHERE token_hash = %s AND status = ANY(%s) RETURNING 1",
                    (now, now, TOKEN_RESUME, h, list(CLAIMABLE)),
                )
            )

    def finish_token(self, token: str, status: str, result: Dict[str, Any]) -> None:
        h, status, result = token_hash(check_token(token)), _token_status(status), _json(result, "result")
        with self.transaction() as c:
            self._rows(
                c,
                f"UPDATE {SCHEMA}.plan_tokens SET status = %s, result = %s, done_at = %s WHERE token_hash = %s",
                (status, self._Jsonb(result), _utcnow() if status == "done" else None, h),
            )

    _WRITE_COLS = (
        "plan_id, workout_key, version, date_local, role, dto_hash, state, garmin_workout_id, "
        "garmin_schedule_id, state_changed_at, linked_activity_id, link_status, link_checked_at"
    )

    def _write_rows(self, where: str, params: tuple) -> List[Dict[str, Any]]:
        with self.transaction() as c:
            rows = self._rows(
                c,
                f"SELECT {self._WRITE_COLS} FROM {SCHEMA}.plan_workouts {where} "
                "ORDER BY plan_id, date_local, workout_key",
                params,
            )
        return [dict(zip(self._WRITE_COLS.split(", "), r)) for r in rows]

    def write_rows(self, plan_id: str) -> List[Dict[str, Any]]:
        return self._write_rows("WHERE plan_id = %s", (check_plan_id(plan_id),))

    def all_write_rows(self) -> List[Dict[str, Any]]:
        return self._write_rows("", ())

    def put_workout(self, plan_id: str, row: Mapping[str, Any]) -> None:
        pid, r = check_plan_id(plan_id), _workout_args(row)
        with self.transaction() as c:
            if not self._rows(c, f"SELECT 1 FROM {SCHEMA}.plans WHERE plan_id = %s", (pid,)):
                raise PlanNotFound("plans: no plan with this id")
            self._rows(
                c,
                f"INSERT INTO {SCHEMA}.plan_workouts (plan_id, workout_key, version, date_local, role, dto_hash, "
                "state, garmin_workout_id, garmin_schedule_id, state_changed_at) VALUES (%s, %s, %s, %s, %s, %s, "
                "%s, %s, %s, %s) ON CONFLICT (plan_id, workout_key) DO UPDATE SET version = EXCLUDED.version, "
                "date_local = EXCLUDED.date_local, role = EXCLUDED.role, dto_hash = EXCLUDED.dto_hash, "
                "state = EXCLUDED.state, garmin_workout_id = EXCLUDED.garmin_workout_id, "
                "garmin_schedule_id = EXCLUDED.garmin_schedule_id, state_changed_at = EXCLUDED.state_changed_at",
                (
                    pid,
                    r["workout_key"],
                    r["version"],
                    r["date_local"],
                    r["role"],
                    r["dto_hash"],
                    r["state"],
                    r["garmin_workout_id"],
                    r["garmin_schedule_id"],
                    _utcnow(),
                ),
            )

    _FINISH_SQL = (
        f"UPDATE {SCHEMA}.plans SET status = 'finished', updated_at = now(), ended_at = now() "
        "WHERE status = 'active' AND race_date < %s"
    )

    def finish_past(self, today, account_fp=None):
        day = _date_arg(today, "today")
        fp = _fp(account_fp) if account_fp is not None else None
        with self.transaction() as c:
            if fp is None:
                rows = self._rows(c, self._FINISH_SQL + " RETURNING 1", (day,))
            else:
                rows = self._rows(c, self._FINISH_SQL + " AND account_fp = %s RETURNING 1", (day, fp))
        if rows:
            LOG.info("plans: %d plan(s) finished (their race date passed)", len(rows))
        return len(rows)

    def move_plan(self, plan_id: str, status: str, today: Optional[dt.date] = None) -> None:
        pid, status = check_plan_id(plan_id), _plan_status(status)
        day = _date_arg(today, "today") if today is not None else None
        with self.transaction() as c:
            rows = self._rows(c, f"SELECT account_fp, status FROM {SCHEMA}.plans WHERE plan_id = %s FOR UPDATE", (pid,))
            if not rows:
                raise PlanNotFound("plans: no plan with this id")
            fp, current = rows[0]
            if status == "active" and current != "active":
                if day is not None:
                    self._rows(c, self._FINISH_SQL + " AND account_fp = %s", (day, fp))
                if self._rows(c, f"SELECT 1 FROM {SCHEMA}.plans WHERE account_fp = %s AND status = 'active'", (fp,)):
                    raise PlanConflict("plans: another plan of this account is active")
                self._rows(c, f"UPDATE {SCHEMA}.plans SET activated_at = now() WHERE plan_id = %s", (pid,))
            ended = "now()" if status in ("cancelled", "finished") else "ended_at"
            self._rows(
                c,
                f"UPDATE {SCHEMA}.plans SET status = %s, updated_at = now(), ended_at = {ended} WHERE plan_id = %s",
                (status, pid),
            )

    # --- Stage 3: tracking links and feedback ---

    def tracked_plan(self, account_fp):
        """The plan tracking, the status reports, log_feedback and plan_review_week follow: the account's active
        plan, or None while it has none (a draft is never tracked; get_plan(account_fp) still gives it)."""
        return _active_only(self.get_plan(account_fp))

    _LINK_COLS = (
        "workout_key, version, date_local, role, dto_hash, state, garmin_workout_id, linked_activity_id, "
        "link_status, link_checked_at"
    )

    def links(self, plan_id):
        with self.transaction() as c:
            rows = self._rows(
                c,
                f"SELECT {self._LINK_COLS} FROM {SCHEMA}.plan_workouts WHERE plan_id = %s "
                "ORDER BY date_local, workout_key",
                (check_plan_id(plan_id),),
            )
        return [dict(zip(self._LINK_COLS.split(", "), r)) for r in rows]

    def save_links(self, plan_id, version, links, checked_at=None):
        pid = check_plan_id(plan_id)
        version = _small_int(version, 1, 1_000_000, "version")
        items = [check_link(link) for link in links]
        local = f"{SCHEMA}.plan_workouts.state = '{LOCAL_STATE}'"
        sql = (
            f"INSERT INTO {SCHEMA}.plan_workouts (plan_id, workout_key, version, date_local, role, dto_hash, state, "
            "linked_activity_id, link_status, link_checked_at) "
            f"VALUES (%s, %s, %s, %s, %s, %s, '{LOCAL_STATE}', %s, %s, coalesce(%s::timestamptz, now())) "
            "ON CONFLICT (plan_id, workout_key) DO UPDATE SET linked_activity_id = EXCLUDED.linked_activity_id, "
            "link_status = EXCLUDED.link_status, link_checked_at = EXCLUDED.link_checked_at, "
            f"version = CASE WHEN {local} THEN EXCLUDED.version ELSE {SCHEMA}.plan_workouts.version END, "
            f"date_local = CASE WHEN {local} THEN EXCLUDED.date_local ELSE {SCHEMA}.plan_workouts.date_local END, "
            f"role = CASE WHEN {local} THEN EXCLUDED.role ELSE {SCHEMA}.plan_workouts.role END, "
            f"dto_hash = CASE WHEN {local} THEN EXCLUDED.dto_hash ELSE {SCHEMA}.plan_workouts.dto_hash END"
        )
        with self.transaction() as c:
            if not self._rows(c, f"SELECT 1 FROM {SCHEMA}.plans WHERE plan_id = %s", (pid,)):
                raise PlanNotFound("plans: no plan with this id")
            for i in items:
                self._rows(
                    c,
                    sql,
                    (
                        pid,
                        i["workout_key"],
                        version,
                        i["date_local"],
                        i["role"],
                        i["dto_hash"],
                        i["linked_activity_id"],
                        i["link_status"],
                        checked_at,
                    ),
                )
        return len(items)

    def save_feedback(self, plan_id, workout_key, rpe=None, pain=None, pain_location=None, sharp=None):
        pid, key = check_plan_id(plan_id), check_workout_key(workout_key)
        sql = (
            f"INSERT INTO {SCHEMA}.plan_feedback (plan_id, workout_key, rpe, pain, pain_location, sharp) "
            "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (plan_id, workout_key) DO UPDATE SET rpe = EXCLUDED.rpe, "
            "pain = EXCLUDED.pain, pain_location = EXCLUDED.pain_location, sharp = EXCLUDED.sharp, "
            "updated_at = now() RETURNING (xmax = 0)"
        )
        with self.transaction() as c:
            if not self._rows(c, f"SELECT 1 FROM {SCHEMA}.plans WHERE plan_id = %s", (pid,)):
                raise PlanNotFound("plans: no plan with this id")
            # the fields not given keep their stored values (merge_feedback), read under a row lock
            got = self._rows(
                c,
                f"SELECT rpe, pain, pain_location, sharp FROM {SCHEMA}.plan_feedback "
                "WHERE plan_id = %s AND workout_key = %s FOR UPDATE",
                (pid, key),
            )
            old = dict(zip(("rpe", "pain", "pain_location", "sharp"), got[0])) if got else None
            rpe, pain, location, sharp = merge_feedback(old, rpe, pain, pain_location, sharp)
            rows = self._rows(c, sql, (pid, key, rpe, pain, location, sharp))
        return bool(rows[0][0])

    _FEEDBACK_COLS = "plan_id, workout_key, rpe, pain, pain_location, sharp, created_at, updated_at"

    def feedback(self, plan_id):
        with self.transaction() as c:
            rows = self._rows(
                c,
                f"SELECT {self._FEEDBACK_COLS} FROM {SCHEMA}.plan_feedback WHERE plan_id = %s ORDER BY workout_key",
                (check_plan_id(plan_id),),
            )
        return [dict(zip(self._FEEDBACK_COLS.split(", "), r)) for r in rows]

    # --- 1.2.5: feedback by date (no plan) ---

    def save_day_feedback(self, account_fp, day, rpe=None, pain=None, pain_location=None, sharp=None):
        fp, day = _day_args(account_fp, day)
        _check_given(rpe, pain, pain_location, sharp)
        sql = (
            f"INSERT INTO {SCHEMA}.day_feedback (account_fp, day, rpe, pain, pain_location, sharp) "
            "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (account_fp, day) DO UPDATE SET rpe = EXCLUDED.rpe, "
            "pain = EXCLUDED.pain, pain_location = EXCLUDED.pain_location, sharp = EXCLUDED.sharp, "
            "updated_at = now() RETURNING (xmax = 0)"
        )
        with self.transaction() as c:
            # the fields not given keep their stored values (merge_feedback), read under a row lock
            got = self._rows(
                c,
                f"SELECT rpe, pain, pain_location, sharp FROM {SCHEMA}.day_feedback "
                "WHERE account_fp = %s AND day = %s FOR UPDATE",
                (fp, day),
            )
            old = dict(zip(("rpe", "pain", "pain_location", "sharp"), got[0])) if got else None
            rpe, pain, location, sharp = merge_feedback(old, rpe, pain, pain_location, sharp)
            rows = self._rows(c, sql, (fp, day, rpe, pain, location, sharp))
        return bool(rows[0][0])

    def day_feedback(self, account_fp, date_from, date_to):
        fp, first, last = _fp(account_fp), _date_arg(date_from, "date_from"), _date_arg(date_to, "date_to")
        with self.transaction() as c:
            rows = self._rows(
                c,
                f"SELECT {', '.join(DAY_FEEDBACK_KEYS)} FROM {SCHEMA}.day_feedback "
                "WHERE account_fp = %s AND day BETWEEN %s AND %s ORDER BY day",
                (fp, first, last),
            )
        return [dict(zip(DAY_FEEDBACK_KEYS, r)) for r in rows]

    def clear_day_feedback(self, account_fp, day):
        fp, day = _day_args(account_fp, day)
        with self.transaction() as c:
            rows = self._rows(
                c, f"DELETE FROM {SCHEMA}.day_feedback WHERE account_fp = %s AND day = %s RETURNING 1", (fp, day)
            )
        return bool(rows)

    # --- 1.4.0: feedback per activity (ACTIVITY_FEEDBACK=on) ---

    _ACTIVITY_COLS = "activity_id, day, sport, band, moving_s, rpe, equipment, lengths_override, created_at, updated_at"

    def _activity_dict(self, row: tuple) -> Dict[str, Any]:
        out = dict(zip(self._ACTIVITY_COLS.split(", "), row))
        out["equipment"] = None if out["equipment"] is None else list(out["equipment"])  # NULL: never given
        out["lengths_override"] = list(_loads(out["lengths_override"]) or [])
        return out

    def save_activity_feedback(self, account_fp, activity_id, facts, rpe=None, equipment=None, lengths_override=None):
        fp, aid = _activity_args(account_fp, activity_id)
        given = _activity_given(rpe, equipment, lengths_override)
        sql = (
            f"INSERT INTO {SCHEMA}.activity_feedback (account_fp, activity_id, day, sport, band, moving_s, rpe, "
            "equipment, lengths_override) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (account_fp, activity_id) DO UPDATE SET day = EXCLUDED.day, sport = EXCLUDED.sport, "
            "band = EXCLUDED.band, moving_s = EXCLUDED.moving_s, rpe = EXCLUDED.rpe, equipment = EXCLUDED.equipment, "
            f"lengths_override = EXCLUDED.lengths_override, updated_at = now() RETURNING (xmax = 0), {self._ACTIVITY_COLS}"
        )
        with self.transaction() as c:
            # the values not given keep their stored ones (activity_feedback.merge), read under a row lock, after
            # the activity's own lock (a first save has no row to lock)
            self._rows(c, f"SELECT pg_advisory_xact_lock({ACTIVITY_LOCK_CLASS}, hashtext(%s))", (f"{fp}:{aid}",))
            got = self._rows(
                c,
                f"SELECT {self._ACTIVITY_COLS} FROM {SCHEMA}.activity_feedback "
                "WHERE account_fp = %s AND activity_id = %s FOR UPDATE",
                (fp, aid),
            )
            old = self._activity_dict(got[0]) if got else None
            row = _activity_row(old, facts, given, aid)
            rows = self._rows(
                c,
                sql,
                (
                    fp,
                    aid,
                    row["day"],
                    row["sport"],
                    row["band"],
                    row["moving_s"],
                    row["rpe"],
                    row["equipment"],
                    self._Jsonb(row["lengths_override"]),
                ),
            )
        return bool(rows[0][0]), self._activity_dict(rows[0][1:])

    def activity_feedback(self, account_fp, activity_id):
        fp, aid = _activity_args(account_fp, activity_id)
        with self.transaction() as c:
            rows = self._rows(
                c,
                f"SELECT {self._ACTIVITY_COLS} FROM {SCHEMA}.activity_feedback WHERE account_fp = %s AND activity_id = %s",
                (fp, aid),
            )
        return self._activity_dict(rows[0]) if rows else None

    def activity_rpe_history(self, account_fp, sport, band, date_from, date_to):
        fp, first, last = _fp(account_fp), _date_arg(date_from, "date_from"), _date_arg(date_to, "date_to")
        if not isinstance(sport, str) or not isinstance(band, str):
            raise ValueError("plans: sport and band are words")
        with self.transaction() as c:
            rows = self._rows(
                c,
                f"SELECT {self._ACTIVITY_COLS} FROM {SCHEMA}.activity_feedback WHERE account_fp = %s AND sport = %s "
                "AND band = %s AND day BETWEEN %s AND %s ORDER BY day DESC, activity_id DESC",
                (fp, sport, band, first, last),
            )
        return [self._activity_dict(r) for r in rows]

    def clear_activity_feedback(self, account_fp, activity_id):
        fp, aid = _activity_args(account_fp, activity_id)
        with self.transaction() as c:
            rows = self._rows(
                c,
                f"DELETE FROM {SCHEMA}.activity_feedback WHERE account_fp = %s AND activity_id = %s RETURNING 1",
                (fp, aid),
            )
        return bool(rows)

    # --- Stage 4: weekly changes ---

    _CHANGE_COLS = (
        "change_id, plan_id, week_start, kind, from_value, to_value, reason, evidence, status, created_at, updated_at"
    )

    def save_changes(self, plan_id, week_start, changes):
        pid, week = check_plan_id(plan_id), _date_arg(week_start, "week_start")
        items = _checked_changes(changes)
        upsert = (
            f"INSERT INTO {SCHEMA}.plan_changes (change_id, plan_id, week_start, kind, from_value, to_value, "
            "reason, evidence, status) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'proposed') "
            "ON CONFLICT (change_id) DO UPDATE SET kind = EXCLUDED.kind, from_value = EXCLUDED.from_value, "
            "to_value = EXCLUDED.to_value, reason = EXCLUDED.reason, evidence = EXCLUDED.evidence, "
            f"updated_at = now() WHERE {SCHEMA}.plan_changes.status = 'proposed' "
            f"AND {SCHEMA}.plan_changes.plan_id = EXCLUDED.plan_id"
        )
        with self.transaction() as c:
            if not self._rows(c, f"SELECT 1 FROM {SCHEMA}.plans WHERE plan_id = %s FOR UPDATE", (pid,)):
                raise PlanNotFound("plans: no plan with this id")
            self._rows(
                c,
                f"DELETE FROM {SCHEMA}.plan_changes WHERE plan_id = %s AND week_start = %s "
                "AND status = 'proposed' AND NOT (change_id = ANY(%s))",
                (pid, week, [i["change_id"] for i in items]),
            )
            for i in items:
                self._rows(
                    c,
                    upsert,
                    (
                        i["change_id"],
                        pid,
                        week,
                        i["kind"],
                        self._Jsonb(i["from_value"]),
                        self._Jsonb(i["to_value"]),
                        i["reason"],
                        self._Jsonb(i["evidence"]),
                    ),
                )
        return self.changes_of(pid, week_start=week)

    def changes_of(self, plan_id, change_ids=None, week_start=None):
        pid = check_plan_id(plan_id)
        params: List[Any]
        where, params = "plan_id = %s", [pid]
        if change_ids is not None:
            where += " AND change_id = ANY(%s)"
            params.append(_change_ids(change_ids))
        if week_start is not None:
            where += " AND week_start = %s"
            params.append(_date_arg(week_start, "week_start"))
        with self.transaction() as c:
            rows = self._rows(
                c,
                f"SELECT {self._CHANGE_COLS} FROM {SCHEMA}.plan_changes WHERE {where} ORDER BY week_start, change_id",
                tuple(params),
            )
        out = []
        for r in rows:
            row = dict(zip(self._CHANGE_COLS.split(", "), r))
            for k in ("from_value", "to_value", "evidence"):
                row[k] = _loads(row[k]) or {}
            out.append(row)
        return out

    def set_change_status(self, plan_id, change_ids, status):
        pid, ids, status = check_plan_id(plan_id), _change_ids(change_ids), _change_status(status)
        lower = list(CHANGE_STATUSES[: CHANGE_STATUSES.index(status)])
        if not ids or not lower:
            return 0
        with self.transaction() as c:
            rows = self._rows(
                c,
                f"UPDATE {SCHEMA}.plan_changes SET status = %s, updated_at = now() "
                "WHERE plan_id = %s AND change_id = ANY(%s) AND status = ANY(%s) RETURNING 1",
                (status, pid, ids, lower),
            )
        return len(rows)


def _loads(value: Any) -> Any:
    return json.loads(value) if isinstance(value, (str, bytes)) else value


def for_history_store(store: Any) -> Optional[PlanStore]:
    """The plan store beside a history store: its `plan_store` attribute when it has one (the tests' memory
    stores), a PgPlanStore on the same database for a PgHistoryStore, else None."""
    attached = getattr(store, "plan_store", None)
    if attached is not None:
        return attached  # type: ignore[no-any-return]
    dsn = getattr(store, "_dsn", None)
    if isinstance(dsn, str) and dsn:
        return PgPlanStore(dsn)
    return None
