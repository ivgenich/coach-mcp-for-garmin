"""The local database (1.4.1, LOCAL_DB): one SQLite file that stands in for Postgres in a local install.

A local install runs the server over stdio for one person (Claude Desktop or Claude Code start it), with no
Postgres. LOCAL_DB=on (or a file path) gives the training plans with plan tracking and feedback per activity,
the check-ins and the stored activity analyses a store in one SQLite file, through Python's own sqlite3 (no new
package). feature_config allows it only with GARMIN_MCP_TRANSPORT=stdio and without DATABASE_URL or
HISTORY_SEARCH, so a hosted server keeps Postgres. There is no history search, worker or job queue here.

How it is built: each store here is the memory store of its module (plan_store.MemoryPlanStore,
checkin_store.MemoryCheckinStore, analysis_store.MemoryAnalysisStore), whose rules the shared store contract tests
hold equal to the Postgres store's, with its dicts kept in the file. Every call runs inside one SQLite write
transaction (BEGIN IMMEDIATE): it reloads the dicts when another connection changed the file since (PRAGMA
data_version), runs the memory store's method, writes back only the records that changed, and commits. A failure
rolls the transaction back and the next call reloads, so a call is all or nothing, as on Postgres. Two server
processes on one file (Claude Desktop and Claude Code at once) wait for each other.

The file holds two tables (SCHEMA): meta (the account fingerprint's salt, the bound account, the install tag,
shared by the three stores like history.meta) and records (one row per stored record: its kind, its key and its
value as JSON). The same values as on Postgres, and only those: numbers, fixed words, dates and the plan's own
JSON; never a Garmin name, title or note. The retention is the memory store's, which is the Postgres store's:
plans, tokens and feedback (plan_store), check-ins after 90 days, analyses after the history's retention. The app
runs it at startup and once a day (feature_startup.start_local_upkeep).

The file is created owner-only (0600, a folder it creates 0700) under the user's data folder by default
(feature_config.default_local_path); a file that others can read is made owner-only when opened. Deleting the
file is the local HISTORY_FORGET. Every sqlite3 error becomes plan_store.StoreError with a fixed text, raised `from None`, and one
log line with the error's class name only: never a value, a key or the path.

The account: with no history index to record it, bind_account() records the signed-in Garmin profile's
fingerprint the first time (history_store.account_check's rules: a later, different account sets
account_mismatch and nothing is overwritten). feature_startup.start_local_upkeep calls it at each start and once a
day with the profile id of one guarded Garmin read (get_stats).
"""

from __future__ import annotations

import copy
import datetime as dt
import hmac
import json
import logging
import os
import secrets
import sqlite3
import stat
import threading
from typing import Any, Callable, Dict, Optional, Tuple

import analysis_store
import checkin_store
import plan_store as ps
import workout_copies

LOG = logging.getLogger("garmin_ext.local_db")

SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS records (
    kind  TEXT NOT NULL,
    key   TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (kind, key)
) WITHOUT ROWID;
"""
BUSY_TIMEOUT_S = 10.0

ACCOUNT_OK = "ok"
ACCOUNT_NEW = "new"
ACCOUNT_MISMATCH = "mismatch"

ERR_OPEN = "local database: cannot open the file"
ERR_NEWER = "local database: the file was made by a newer version of this server"
ERR_NOT_FILE = "local database: the path is not a regular file"
ERR_DB = "local database: database error"
ERR_BUSY = "local database: busy (another server process holds it); try again"


def _error(text: str, exc: Optional[BaseException] = None) -> ps.StoreError:
    """The StoreError for a failure, and one log line with the class name only."""
    error = ps.StoreError(text, exc)
    LOG.warning("%s (%s)", text, error.label())
    return error


def _owner_only(path: str) -> None:
    """Create the file (and its missing folders) owner-only, or make an existing one owner-only. POSIX only."""
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, mode=0o700, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
    except FileExistsError:
        pass
    info = os.stat(path)
    if not stat.S_ISREG(info.st_mode):
        raise _error(ERR_NOT_FILE)
    if os.name != "nt" and info.st_mode & 0o077:
        os.chmod(path, 0o600)


class LocalDB:
    """The SQLite file: opened (and created owner-only) once; connect() gives each store its own connection."""

    def __init__(self, path: str) -> None:
        if not isinstance(path, str) or not os.path.isabs(path):
            raise ValueError("local database: the path must be absolute")
        self._path = path
        try:
            _owner_only(path)
            conn = self.connect()
        except ps.StoreError:
            raise
        except (OSError, sqlite3.Error) as exc:
            raise _error(ERR_OPEN, exc) from None
        try:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if version > SCHEMA_VERSION:
                raise _error(ERR_NEWER)
            conn.executescript(SCHEMA)
            if version < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        except sqlite3.Error as exc:
            raise _error(ERR_OPEN, exc) from None
        finally:
            conn.close()

    def __repr__(self) -> str:  # never the path
        return "LocalDB()"

    def connect(self) -> sqlite3.Connection:
        """A connection in autocommit mode (the stores BEGIN themselves), usable from any thread under the store's
        lock, waiting up to BUSY_TIMEOUT_S for another process's transaction."""
        try:
            return sqlite3.connect(self._path, timeout=BUSY_TIMEOUT_S, isolation_level=None, check_same_thread=False)
        except sqlite3.Error as exc:
            raise _error(ERR_OPEN, exc) from None


# --- the JSON form of the memory stores' keys and values ---------------------------------------------------------
# Dates, times and tuples get a tag ({"~t": ..., "v": ...}); a dict that has a "~t" key of its own is wrapped, so
# no stored value is ever read back as something else.

TAG = "~t"


def encode(value: Any) -> Any:
    if isinstance(value, dt.datetime):
        return {TAG: "dt", "v": value.isoformat()}
    if isinstance(value, dt.date):
        return {TAG: "d", "v": value.isoformat()}
    if isinstance(value, tuple):
        return {TAG: "tu", "v": [encode(x) for x in value]}
    if isinstance(value, list):
        return [encode(x) for x in value]
    if isinstance(value, dict):
        if not all(isinstance(k, str) for k in value):
            raise TypeError("local database: a stored mapping has a key that is not text")
        out = {k: encode(v) for k, v in value.items()}
        return {TAG: "map", "v": out} if TAG in value else out
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    raise TypeError(f"local database: cannot store a {type(value).__name__}")


def decode(value: Any) -> Any:
    if isinstance(value, list):
        return [decode(x) for x in value]
    if isinstance(value, dict):
        tag = value.get(TAG)
        if tag is not None and len(value) == 2 and "v" in value:
            raw = value["v"]
            if tag == "dt":
                return dt.datetime.fromisoformat(raw)
            if tag == "d":
                return dt.date.fromisoformat(raw)
            if tag == "tu":
                return tuple(decode(x) for x in raw)
            if tag == "map":
                return {k: decode(v) for k, v in raw.items()}
        return {k: decode(v) for k, v in value.items()}
    return value


def dumps(value: Any) -> str:
    return json.dumps(encode(value), sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def loads(text: str) -> Any:
    return decode(json.loads(text))


# The key of each record kind as its memory store's dict has it: the type, or the types of the tuple's parts.
KEY_SHAPES: Dict[str, Any] = {
    "plan.plans": str,
    "plan.versions": (str, int),
    "plan.workouts": (str, str),
    "plan.tokens": str,
    "plan.feedback": (str, str),
    "plan.day_feedback": (str, dt.date),
    "plan.activity_feedback": (str, int),
    "plan.changes": str,
    "checkin.rows": (str, dt.date),
    "analysis.rows": (str, int, str),
    "workout.copies": (str, str, int),
}


def load_key(kind: str, text: str) -> Any:
    """The key of a `kind` record; TypeError when it does not have the kind's shape (KEY_SHAPES)."""
    raw = json.loads(text)
    key, shape = decode(raw), KEY_SHAPES[kind]
    if isinstance(shape, tuple):  # exact types: True is no int here, and a datetime no date
        fits = isinstance(key, tuple) and isinstance(raw["v"], list) and tuple(type(x) for x in key) == shape
    else:
        fits = type(key) is shape
    if not fits:
        raise TypeError("local database: a record key has the wrong shape")
    return key


# --- the durable memory stores ---------------------------------------------------------------------------------


class _Durable:
    """A memory store whose dicts live in the file (module docstring). Subclasses name their dicts (_TABLES:
    attribute -> record kind) and their public methods (_OPS); meta is the shared meta table."""

    _TABLES: Dict[str, str] = {}
    _OPS: Tuple[str, ...] = ()
    LOCAL = True  # the tools' answers name the local way out (delete the file), never HISTORY_FORGET

    def _attach(self, db: LocalDB) -> None:
        self._db = db
        self._conn = db.connect()
        self._op_lock = threading.RLock()
        self._depth = 0
        self._seen: Optional[int] = None
        self._clean: Dict[str, Dict[Any, Any]] = {}
        self._run(lambda: None, (), {})  # read the file now: a file that cannot be read fails here

    def __repr__(self) -> str:  # never the path
        return f"{type(self).__name__}()"

    def _run(self, fn: Callable[..., Any], args: Tuple[Any, ...], kwargs: Dict[str, Any]) -> Any:
        with self._op_lock:
            if self._depth:  # a method the memory store calls from another: already inside the transaction
                return fn(*args, **kwargs)
            self._depth += 1
            try:
                return copy.deepcopy(self._transaction(fn, args, kwargs))
            finally:
                self._depth -= 1

    def _transaction(self, fn: Callable[..., Any], args: Tuple[Any, ...], kwargs: Dict[str, Any]) -> Any:
        conn = self._conn
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.Error as exc:  # the text is read here only, never logged or answered
            busy = isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower()
            raise _error(ERR_BUSY if busy else ERR_DB, exc) from None
        try:
            version = int(conn.execute("PRAGMA data_version").fetchone()[0])
            if version != self._seen:
                try:
                    self._load()
                except (
                    ValueError,
                    TypeError,
                    KeyError,
                    AttributeError,
                ) as exc:  # a record that is not ours (hand edit)
                    raise _error(ERR_DB, exc) from None
            result = fn(*args, **kwargs)
            self._flush()
            conn.execute("COMMIT")
            self._seen = version  # this connection's own commits leave data_version as it is
            return result
        except BaseException as exc:
            self._seen = None  # the dicts may hold the failed call's changes: read the file again next time
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            if isinstance(exc, sqlite3.Error):
                raise _error(ERR_DB, exc) from None
            if isinstance(exc, (TypeError, ValueError)) and str(exc).startswith("local database:"):
                raise _error(ERR_DB, exc) from None
            raise

    def _load(self) -> None:
        conn = self._conn
        meta = {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM meta")}
        self.meta = dict(meta)  # type: ignore[attr-defined]  # the memory store's attribute
        self._clean = {"meta": meta}
        kinds = {kind: attr for attr, kind in self._TABLES.items()}
        live: Dict[str, Dict[Any, Any]] = {attr: {} for attr in self._TABLES}
        clean: Dict[str, Dict[Any, Any]] = {attr: {} for attr in self._TABLES}
        marks = ", ".join("?" for _ in kinds)
        for kind, key, value in conn.execute(
            f"SELECT kind, key, value FROM records WHERE kind IN ({marks})", tuple(kinds)
        ):
            attr = kinds[kind]
            k = load_key(kind, key)
            live[attr][k] = loads(value)
            clean[attr][k] = loads(value)
        for attr in self._TABLES:
            setattr(self, attr, live[attr])
        self._clean.update(clean)

    def _flush(self) -> None:
        conn = self._conn
        meta, was = self.meta, self._clean["meta"]  # type: ignore[attr-defined]
        for key, value in meta.items():
            if was.get(key) != value:
                conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (str(key), str(value)))
                was[key] = value
        for key in [k for k in was if k not in meta]:
            conn.execute("DELETE FROM meta WHERE key = ?", (key,))
            del was[key]
        missing = object()
        for attr, kind in self._TABLES.items():
            rows, old = getattr(self, attr), self._clean[attr]
            for k, v in rows.items():
                if old.get(k, missing) != v:
                    text = dumps(v)
                    conn.execute(
                        "INSERT OR REPLACE INTO records (kind, key, value) VALUES (?, ?, ?)", (kind, dumps(k), text)
                    )
                    old[k] = loads(text)
            for k in [k for k in old if k not in rows]:
                conn.execute("DELETE FROM records WHERE kind = ? AND key = ?", (kind, dumps(k)))
                del old[k]

    def bind_account(self, profile_id: Any) -> Tuple[str, str]:
        """(fingerprint, ACCOUNT_OK | ACCOUNT_NEW | ACCOUNT_MISMATCH) for the signed-in Garmin profile id:
        history_store.account_check's rules on the shared meta table, except that the bound account signed in
        again clears the flag another one set (nothing is written under the flag, so its data comes back as it
        was; the answers tell the user to sign in to it again)."""
        return self._run(self._bind, (profile_id,), {})  # type: ignore[no-any-return]

    def _bind(self, profile_id: Any) -> Tuple[str, str]:
        meta = self.meta  # type: ignore[attr-defined]
        pid = str(profile_id).strip() if isinstance(profile_id, (int, str)) and not isinstance(profile_id, bool) else ""
        if not pid:
            raise ValueError("local database: a Garmin profile id is required")
        salt = meta.setdefault(ps.META_SALT, secrets.token_hex(32))
        fp = ps.fingerprint(salt, pid)
        stored = meta.get(ps.META_ACCOUNT)
        if not stored:
            meta[ps.META_ACCOUNT] = fp
            return fp, ACCOUNT_NEW
        if hmac.compare_digest(str(stored), fp):
            if meta.pop(ps.META_MISMATCH, None) is not None:
                LOG.info("local database: the first Garmin account is back")
            return fp, ACCOUNT_OK
        if meta.get(ps.META_MISMATCH) != "yes":
            meta[ps.META_MISMATCH] = "yes"
            LOG.warning("local database: the Garmin account changed; the stored data stays hidden")
        return str(stored), ACCOUNT_MISMATCH

    def account_bound(self) -> bool:
        """True when an account is recorded (bound, or flagged as another one)."""
        return bool(self._run(lambda: bool(self.meta.get(ps.META_ACCOUNT)), (), {}))  # type: ignore[attr-defined]


def _durable_ops(cls: Any) -> Any:
    """Wrap each of cls._OPS so it runs as one transaction on the file (_Durable._run)."""
    for name in cls._OPS:
        inner = getattr(cls.__bases__[1], name)  # the memory store's own method

        def op(self: Any, *args: Any, _inner: Any = inner, **kwargs: Any) -> Any:
            return self._run(_inner.__get__(self), args, kwargs)

        op.__name__ = name
        op.__doc__ = inner.__doc__
        setattr(cls, name, op)
    return cls


@_durable_ops
class SqlitePlanStore(_Durable, ps.MemoryPlanStore):
    """plan_store's interface on the local file."""

    _TABLES = {
        "plans": "plan.plans",
        "versions": "plan.versions",
        "workout_rows": "plan.workouts",
        "tokens": "plan.tokens",
        "feedback_rows": "plan.feedback",
        "day_feedback_rows": "plan.day_feedback",
        "activity_feedback_rows": "plan.activity_feedback",
        "changes": "plan.changes",
    }
    _OPS = (
        "account_fp",
        "install_tag",
        "save_preview",
        "adopt_version",
        "history_account",
        "get_plan",
        "workouts",
        "live_workouts",
        "retention",
        "set_status",
        "tracked_plan",
        "save_links",
        "save_feedback",
        "links",
        "feedback",
        "save_day_feedback",
        "day_feedback",
        "clear_day_feedback",
        "mark_red_flag",
        "red_flag_held",
        "clear_red_flag",
        "save_activity_feedback",
        "activity_feedback",
        "activity_rpe_history",
        "clear_activity_feedback",
        "save_changes",
        "changes_of",
        "set_change_status",
        "issue_token",
        "token_row",
        "claim_token",
        "finish_token",
        "write_rows",
        "all_write_rows",
        "put_workout",
        "finish_past",
        "move_plan",
    )

    def __init__(self, db: LocalDB, clock: Callable[[], dt.datetime] = ps._utcnow) -> None:
        ps.MemoryPlanStore.__init__(self, clock)
        self._attach(db)


@_durable_ops
class SqliteCheckinStore(_Durable, checkin_store.MemoryCheckinStore):
    """checkin_store's interface on the local file."""

    _TABLES = {"rows": "checkin.rows"}
    _OPS = (
        "account_fp",
        "recorded_account",
        "save",
        "checkins",
        "clear",
        "clear_all",
        "mark_red_flag",
        "red_flag_held",
        "clear_red_flag",
        "retention",
    )

    def __init__(self, db: LocalDB, clock: Callable[[], dt.datetime] = checkin_store._utcnow) -> None:
        checkin_store.MemoryCheckinStore.__init__(self, clock)
        self._attach(db)


@_durable_ops
class SqliteAnalysisStore(_Durable, analysis_store.MemoryAnalysisStore):
    """analysis_store's interface on the local file (no worker: no backfill; the app's start re-derives the rows
    of an older rules or metrics version, feature_startup.rederive_without_worker)."""

    _TABLES = {"rows": "analysis.rows"}
    _OPS = (
        "account_fp",
        "recorded_account",
        "save",
        "replace",
        "delete",
        "forget",
        "stored",
        "trend_rows",
        "stale",
        "stale_accounts",
        "retention",
    )

    def __init__(self, db: LocalDB, today: Callable[[], dt.date] = analysis_store._today) -> None:
        analysis_store.MemoryAnalysisStore.__init__(self, today)
        self._attach(db)
        self.workout_copies = SqliteWorkoutCopies(db, today)  # workout_copies.beside() finds it here


@_durable_ops
class SqliteWorkoutCopies(_Durable, workout_copies.MemoryWorkoutCopies):
    """workout_copies' interface on the local file."""

    _TABLES = {"rows": "workout.copies"}
    _OPS = ("save", "find", "retention")

    def __init__(self, db: LocalDB, today: Callable[[], dt.date] = analysis_store._today) -> None:
        workout_copies.MemoryWorkoutCopies.__init__(self, today)
        self._attach(db)


# --- the app's stores, one of each per file -------------------------------------------------------------------

_STORES: Dict[Tuple[str, str], Any] = {}
_DBS: Dict[str, LocalDB] = {}
_LOCK = threading.Lock()
_KINDS = {"plan": SqlitePlanStore, "checkin": SqliteCheckinStore, "analysis": SqliteAnalysisStore}


def store(kind: str, path: str) -> Any:
    """The app's store of `kind` (plan, checkin or analysis) on the file `path`, built once."""
    with _LOCK:
        key = (kind, path)
        if key not in _STORES:
            db = _DBS.get(path)
            if db is None:
                db = _DBS[path] = LocalDB(path)
            _STORES[key] = _KINDS[kind](db)
        return _STORES[key]
