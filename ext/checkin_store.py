"""The morning check-ins in Postgres (schema "history", migration 006) or in memory (1.3.0, CHECKIN=on).

PgCheckinStore(dsn) is the real store (psycopg 3, imported only when it is created); MemoryCheckinStore backs
the unit tests and the evals. Both have the same methods and rules. Like plan_store: one short connection per
call; every value is checked in Python (checkin.py) before any SQL runs, so Postgres never writes a failing
row's values to its own log; every driver error becomes plan_store.StoreError with a fixed text, raised `from
None`, and one log line with the SQLSTATE and the driver's class name only. No log line, error text or answer
of this module holds a check-in value, a date or an account fingerprint.

CHECKIN=on needs only DATABASE_URL, not HISTORY_SEARCH: migrate() runs 006_checkins.sql on its own (schema
history, history.meta and history.checkins, all idempotent) under history_store's advisory lock, and the app
calls it at startup (feature_startup.start_checkin_setup). With HISTORY_SEARCH=on, history_store.migrate() runs
the same file as version 6.

The account: account_fp(profile_id) is history_store's fingerprint (HMAC of the Garmin profile id with the salt
in history.meta, the same salt the history index and the plans use), so the three agree. recorded_account() is
the account the history index recorded, when it runs. Every read and write first checks, in its own
transaction, that history.meta does not flag another account (account_mismatch, or a recorded account that is
not this one): AccountRefused then, and nothing is read or written.

Retention, so 90 days hold even when no history worker runs: save() and checkins() delete the account's records
older than checkin.CHECKIN_DAYS in the same transaction as the write or the read (and checkins() never returns
one); retention() deletes every account's old records, and the app calls it at each start when DATABASE_URL is
set (feature_startup: after migrate() with CHECKIN=on, else only when the table is there), as does
history_jobs.sweep daily when the history worker runs. HISTORY_FORGET drops the schema with everything.

Two first saves of the same day at once: save() takes a transaction-level advisory lock on (account, day) before
it reads the stored record, so the second waits and merges into the first's record (SELECT ... FOR UPDATE alone
locks nothing while no row exists). The lock uses the two-key form, a key space apart from the one-key
MIGRATE_LOCK_ID.
"""

from __future__ import annotations

import contextlib
import copy
import datetime as dt
import hmac
import logging
import os
import re
import secrets
import threading
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import checkin
import plan_store as ps

LOG = logging.getLogger("garmin_ext.checkin")

SCHEMA = "history"
SQL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "history_sql", "006_checkins.sql")
MIGRATE_LOCK_ID = 0x636F6163  # history_store.MIGRATE_LOCK_ID: the app, a worker and this never migrate at once
# save()'s pg_advisory_xact_lock(SAVE_LOCK_CLASS, hashtext(account:day)): two int4 keys, a key space Postgres keeps
# apart from the one-bigint MIGRATE_LOCK_ID. A hash collision only makes two saves wait for each other.
SAVE_LOCK_CLASS = 0x63686B6E  # "chkn"
META_SALT = ps.META_SALT
META_ACCOUNT = ps.META_ACCOUNT
META_MISMATCH = ps.META_MISMATCH
FP_RE = re.compile(r"^[0-9a-f]{64}$")
COLUMNS = ("day",) + checkin.FIELDS + ("created_at", "updated_at")
StoreError = ps.StoreError


class AccountRefused(LookupError):
    """history.meta flags another Garmin account than this one (a fixed text, never a value)."""


def _fp(value: Any) -> str:
    if not isinstance(value, str) or not FP_RE.fullmatch(value):
        raise ValueError("check-in: an account fingerprint is 64 hex characters")
    return value


def _day(value: Any) -> dt.date:
    if not isinstance(value, dt.date) or isinstance(value, dt.datetime):
        raise ValueError("check-in: a day must be a date")
    return value


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _bound(meta: Dict[str, str], fp: str) -> None:
    """AccountRefused when `meta` (history.meta's account keys) flags another account than `fp`."""
    if meta.get(META_MISMATCH) == "yes":
        raise AccountRefused("check-in: the stored data belongs to another Garmin account")
    recorded = meta.get(META_ACCOUNT)
    if recorded and not hmac.compare_digest(str(recorded), fp):
        raise AccountRefused("check-in: the stored data belongs to another Garmin account")


def _recorded(meta: Dict[str, str]) -> Tuple[Optional[str], bool]:
    mismatch = meta.get(META_MISMATCH) == "yes"
    value = meta.get(META_ACCOUNT)
    return (None if mismatch or not (isinstance(value, str) and FP_RE.fullmatch(value)) else value), mismatch


def _profile(profile_id: Any) -> str:
    if isinstance(profile_id, bool) or not isinstance(profile_id, (int, str)) or not str(profile_id).strip():
        raise ValueError("check-in: a Garmin profile id is required")
    return str(profile_id).strip()


class MemoryCheckinStore:
    """The store over dicts (tests, the evals). `clock` gives the time (UTC). `meta` is history.meta's keys."""

    def __init__(self, clock: Callable[[], dt.datetime] = _utcnow) -> None:
        self._lock = threading.RLock()
        self._clock = clock
        self.meta: Dict[str, str] = {}
        self.rows: Dict[Tuple[str, dt.date], Dict[str, Any]] = {}
        self.is_ready = True

    def migrate(self) -> None:
        return None

    def ready(self) -> bool:
        return self.is_ready

    def account_fp(self, profile_id: Any) -> str:
        pid = _profile(profile_id)
        with self._lock:
            salt = self.meta.setdefault(META_SALT, secrets.token_hex(32))
        return ps.fingerprint(salt, pid)

    def recorded_account(self) -> Tuple[Optional[str], bool]:
        with self._lock:
            return _recorded(dict(self.meta))

    def save(self, account_fp: Any, day: Any, given: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
        """Merge `given` (checkin.given_fields) into the account's record of `day` (checkin.merge) and store it,
        after deleting the account's records past the cutoff; (the old record or None, the new record)."""
        fp, day = _fp(account_fp), _day(day)
        fields = checkin.given_fields(**given)
        now = self._clock()
        with self._lock:
            _bound(self.meta, fp)
            gone = checkin.cutoff(now)
            for key in [k for k in self.rows if k[0] == fp and k[1] < gone]:
                del self.rows[key]
            stored = self.rows.get((fp, day))
            old = {f: stored[f] for f in checkin.FIELDS} if stored else None
            new = checkin.merge(old, fields)
            self.rows[(fp, day)] = {
                **new,
                "day": day,
                "created_at": stored["created_at"] if stored else now,
                "updated_at": now,
            }
        return old, new

    def cutoff(self) -> dt.date:
        """The first day whose records are kept now (checkin.cutoff at this store's clock)."""
        return checkin.cutoff(self._clock())

    def checkins(self, account_fp: Any, date_from: Any, date_to: Any) -> List[Dict[str, Any]]:
        """The account's records from date_from to date_to (both included, never one past the cutoff), newest
        first, after deleting the account's records past the cutoff."""
        fp, first, last = _fp(account_fp), _day(date_from), _day(date_to)
        with self._lock:
            _bound(self.meta, fp)
            gone = checkin.cutoff(self._clock())
            for key in [k for k in self.rows if k[0] == fp and k[1] < gone]:
                del self.rows[key]
            first = max(first, gone)
            rows = [copy.deepcopy(r) for (f, d), r in self.rows.items() if f == fp and first <= d <= last]
        return sorted(rows, key=lambda r: r["day"], reverse=True)

    def clear(self, account_fp: Any, day: Any) -> bool:
        fp, day = _fp(account_fp), _day(day)
        with self._lock:
            _bound(self.meta, fp)
            return self.rows.pop((fp, day), None) is not None

    def clear_all(self, account_fp: Any) -> int:
        fp = _fp(account_fp)
        with self._lock:
            _bound(self.meta, fp)
            keys = [k for k in self.rows if k[0] == fp]
            for key in keys:
                del self.rows[key]
        return len(keys)

    def retention(self, now: Optional[dt.datetime] = None, *, only_if_present: bool = False) -> int:
        gone = checkin.cutoff(now or self._clock())
        with self._lock:
            keys = [k for k in self.rows if k[1] < gone]
            for key in keys:
                del self.rows[key]
        return len(keys)


# --- Postgres ---------------------------------------------------------------------------------------------------


def _psycopg() -> Any:
    try:
        import psycopg
    except ImportError:  # pragma: no cover - only with CHECKIN=on in an image without the history packages
        raise StoreError("check-in: psycopg is not installed (build the image with HISTORY=1)") from None
    return psycopg


def _db_error(text: str, exc: BaseException) -> StoreError:
    """The StoreError for a driver error, and one log line with the SQLSTATE and the class name only."""
    error = StoreError(text, exc)
    LOG.warning("%s (%s)", text, error.label())
    return error


class PgCheckinStore:
    """The store on Postgres (psycopg 3); its table comes from 006_checkins.sql (migrate())."""

    def __init__(self, dsn: str) -> None:
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValueError("check-in: DATABASE_URL is empty")
        self._dsn = dsn
        self._psycopg = _psycopg()

    def __repr__(self) -> str:  # never the URL
        return "PgCheckinStore()"

    @contextlib.contextmanager
    def transaction(self) -> Iterator[Any]:
        import jobqueue

        try:  # the limits every history connection carries (jobqueue), named in pg_stat_activity
            conn = self._psycopg.connect(
                self._dsn,
                connect_timeout=jobqueue.CONNECT_TIMEOUT_S,
                application_name="coach-mcp-checkin",
                options=jobqueue.pg_options(jobqueue.STATEMENT_TIMEOUT_MS),
            )
        except self._psycopg.Error as exc:
            raise _db_error("check-in: cannot connect to the database", exc) from None
        try:
            with conn:
                yield conn
        except self._psycopg.Error as exc:
            raise _db_error("check-in: database error", exc) from None
        finally:
            conn.close()

    def _rows(self, conn: Any, sql: str, params: Optional[Tuple[Any, ...]] = None) -> List[Tuple[Any, ...]]:
        try:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return list(cur.fetchall()) if cur.description else []
        except self._psycopg.Error as exc:
            raise _db_error("check-in: database error", exc) from None

    def migrate(self) -> None:
        """006_checkins.sql, under history_store's advisory lock (a second service waits for the first)."""
        with open(SQL_FILE, encoding="utf-8") as fh:
            sql = fh.read()
        with self.transaction() as c:
            self._rows(c, "SET LOCAL statement_timeout = '300s'")
            self._rows(c, "SET LOCAL lock_timeout = '120s'")
            self._rows(c, "SELECT pg_advisory_xact_lock(%s)", (MIGRATE_LOCK_ID,))
            self._rows(c, sql)

    def ready(self) -> bool:
        with self.transaction() as c:
            return self._rows(c, "SELECT to_regclass(%s)", (f"{SCHEMA}.checkins",))[0][0] is not None

    def cutoff(self) -> dt.date:
        """The first day whose records are kept now (checkin.cutoff, UTC now)."""
        return checkin.cutoff(_utcnow())

    def _meta(self, c: Any) -> Dict[str, str]:
        rows = self._rows(
            c, f"SELECT key, value FROM {SCHEMA}.meta WHERE key = ANY(%s)", ([META_ACCOUNT, META_MISMATCH],)
        )
        return {str(k): str(v) for k, v in rows}

    def account_fp(self, profile_id: Any) -> str:
        pid = _profile(profile_id)
        salt = secrets.token_hex(32)
        sql = (
            f"WITH ins AS (INSERT INTO {SCHEMA}.meta (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING "
            f"RETURNING value) SELECT value FROM ins UNION ALL SELECT value FROM {SCHEMA}.meta WHERE key = %s "
            "LIMIT 1"
        )
        with self.transaction() as c:
            rows = self._rows(c, sql, (META_SALT, salt, META_SALT)) or self._rows(
                c, f"SELECT value FROM {SCHEMA}.meta WHERE key = %s", (META_SALT,)
            )
        return ps.fingerprint(str(rows[0][0]), pid)

    def recorded_account(self) -> Tuple[Optional[str], bool]:
        with self.transaction() as c:
            return _recorded(self._meta(c))

    def _lock_day(self, c: Any, fp: str, day: dt.date) -> None:
        """The (account, day) save lock until the transaction ends: a second save of the same day waits here,
        before its read, until the first commits (module docstring)."""
        self._rows(c, f"SELECT pg_advisory_xact_lock({SAVE_LOCK_CLASS}, hashtext(%s))", (f"{fp}:{day.isoformat()}",))

    def save(self, account_fp: Any, day: Any, given: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
        fp, day = _fp(account_fp), _day(day)
        fields = checkin.given_fields(**given)
        gone = checkin.cutoff(_utcnow())
        names = ", ".join(checkin.FIELDS)
        upsert = (
            f"INSERT INTO {SCHEMA}.checkins (account_fp, day, {names}) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (account_fp, day) DO UPDATE SET "
            + ", ".join(f"{f} = EXCLUDED.{f}" for f in checkin.FIELDS)
            + ", updated_at = now()"
        )
        with self.transaction() as c:
            _bound(self._meta(c), fp)
            self._lock_day(c, fp, day)
            self._rows(c, f"DELETE FROM {SCHEMA}.checkins WHERE account_fp = %s AND day < %s", (fp, gone))
            got = self._rows(
                c, f"SELECT {names} FROM {SCHEMA}.checkins WHERE account_fp = %s AND day = %s FOR UPDATE", (fp, day)
            )
            old = dict(zip(checkin.FIELDS, got[0])) if got else None
            new = checkin.merge(old, fields)  # a CheckinError rolls the transaction back, the purge too
            self._rows(c, upsert, (fp, day) + tuple(new[f] for f in checkin.FIELDS))
        return old, new

    def checkins(self, account_fp: Any, date_from: Any, date_to: Any) -> List[Dict[str, Any]]:
        fp, first, last = _fp(account_fp), _day(date_from), _day(date_to)
        gone = checkin.cutoff(_utcnow())
        first = max(first, gone)
        with self.transaction() as c:
            _bound(self._meta(c), fp)
            self._rows(c, f"DELETE FROM {SCHEMA}.checkins WHERE account_fp = %s AND day < %s", (fp, gone))
            rows = self._rows(
                c,
                f"SELECT {', '.join(COLUMNS)} FROM {SCHEMA}.checkins "
                "WHERE account_fp = %s AND day BETWEEN %s AND %s ORDER BY day DESC",
                (fp, first, last),
            )
        return [dict(zip(COLUMNS, r)) for r in rows]

    def clear(self, account_fp: Any, day: Any) -> bool:
        fp, day = _fp(account_fp), _day(day)
        with self.transaction() as c:
            _bound(self._meta(c), fp)
            rows = self._rows(
                c, f"DELETE FROM {SCHEMA}.checkins WHERE account_fp = %s AND day = %s RETURNING 1", (fp, day)
            )
        return bool(rows)

    def clear_all(self, account_fp: Any) -> int:
        fp = _fp(account_fp)
        with self.transaction() as c:
            _bound(self._meta(c), fp)
            rows = self._rows(c, f"DELETE FROM {SCHEMA}.checkins WHERE account_fp = %s RETURNING 1", (fp,))
        return len(rows)

    def retention(self, now: Optional[dt.datetime] = None, *, only_if_present: bool = False) -> int:
        """Delete every account's records past the cutoff; how many. only_if_present: do nothing when the table
        is not there (the app's start with CHECKIN off never creates it)."""
        gone = checkin.cutoff(now or _utcnow())
        with self.transaction() as c:
            if only_if_present and self._rows(c, "SELECT to_regclass(%s)", (f"{SCHEMA}.checkins",))[0][0] is None:
                return 0
            rows = self._rows(c, f"DELETE FROM {SCHEMA}.checkins WHERE day < %s RETURNING 1", (gone,))
        if rows:
            LOG.info("check-in: retention removed %d record(s)", len(rows))
        return len(rows)


def for_history_store(store: Any) -> Any:
    """The check-in store beside a history store: its `checkin_store` attribute when it has one (the tests'
    memory stores), a PgCheckinStore on the same database for a PgHistoryStore, else None."""
    attached = getattr(store, "checkin_store", None)
    if attached is not None:
        return attached
    dsn = getattr(store, "_dsn", None)
    if isinstance(dsn, str) and dsn:
        return PgCheckinStore(dsn)
    return None
