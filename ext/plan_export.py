"""Export and import of the training plans, their feedback (1.2.5) and the check-ins (1.4.5): one JSON file.

    python launch.py --export-plans FILE      write the file (mode 600); FILE - writes it to stdout, one line
    python launch.py --export-plans - --packed    the same, compressed, in short lines with a checksum (export_file.py)
    python launch.py --import-plans FILE [--rebind-account]
                                              add the file's rows the database does not have yet (FILE -: stdin)

Both need DATABASE_URL (history search's Postgres). The file holds every plan of the database, whatever its
status, with its versions (the inputs and the engine's answer), its sessions and their links to finished
activities (plan_workouts, with the server's own Garmin workout ids), the feedback after a session
(plan_feedback), the weekly changes (plan_changes), the feedback by date (day_feedback, migration 005) and the
feedback per activity (activity_feedback, migration 007, 1.4.0: rpe, equipment and declared lengths) and the
morning check-ins (checkins, migration 006; in the file from 1.4.5) when the database has those tables, and three
meta values: the salt of the account fingerprint, the plan install tag and
the account the database's history index belongs to (account_fp; None before the worker has indexed a day,
and None while the server is signed in to another Garmin account: meta account_mismatch).
It never holds a commit, apply or cancel token, the history days and weeks or their vectors, nor the stored
activity analyses (ANALYSIS_STORE: the worker computes them from Garmin again), the sign-ins or the Garmin login
(those are on /data, not in the database).
It does hold health numbers: keep it private (mode 600, never in the repository or a chat).

The import adds only what is missing: a row whose key the database already has stays as it is, so the same
file imported twice adds nothing the second time, and an older file never overwrites newer rows. Every value
is checked in Python before any SQL runs (plan_store's rule: Postgres would log a failing row's values), and a
file that fails a check changes nothing. On Postgres the CLI first runs history_store's migrations (an empty
database gets the schema), then the import runs in one transaction.

Check-ins are kept 90 days (checkin.CHECKIN_DAYS), so neither the export nor the import takes an older one: an old
file never brings back what the retention removed. A server before 1.4.5 imports a file with check-ins and leaves
them out; a file without them imports here as before.

Accounts. A plan belongs to an account fingerprint made with the database's salt (history.meta fp_salt).
Into a database with no salt yet the import copies the file's salt (and its install tag), so the server's
next fingerprint of the same Garmin account matches the imported rows. A database with another salt (a new
database the server has already used) is refused, unless --rebind-account: then the file's rows move to the
account the database's history index belongs to (meta account_fp, set once the history worker has indexed a
day). A file with rows of several accounts (the old server signed in to another Garmin account once) moves
only the rows of its own history index's account (the file's meta account_fp) and leaves the others out:
moving them too would give one person another account's plans and health numbers. Without that meta value
such a file is refused with --rebind-account; into a database that has no salt yet it imports without the
flag, every account kept as it was. Without --rebind-account a file with no row of the database's account is
refused (a file of another account); rows of other accounts in a file that has the database's own keep their
account. The import never sets account_fp: the history worker does, from Garmin's own answer.

Both stores: MemoryPlanStore (tests and evals: its dicts) and PgPlanStore (SQL on its own connections).
Every text this module prints or raises is fixed: counts, table and column names, never a value.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import activity_feedback as af
import checkin
import plan_store as ps
from export_file import (  # noqa: F401 - re-exported
    FORMAT,
    MAX_FILE_BYTES,
    ImportRefused,
    _FileProblem,
    _json_line,
    _read,
    _write,
    pack,
)

FORMAT_VERSION = 1
_TAG_RE = re.compile(r"[0-9a-f]{8}")  # plan_store.install_tag: 4 random bytes in hex
META_KEYS = (ps.META_SALT, ps.META_INSTALL_TAG, ps.META_ACCOUNT)  # the import writes only the first two
# Read with META_KEYS, never written to the file: while it is "yes" the server is signed in to another account
# than META_ACCOUNT (history_store.account_check keeps the first one), so the file says no account_fp.
READ_KEYS = META_KEYS + (ps.META_MISMATCH,)
DAY_TABLE = "day_feedback"  # migration 005 (1.2.5): read and written only where the table exists
ACTIVITY_TABLE = "activity_feedback"  # migration 007 (1.4.0): the same
CHECKIN_TABLE = "checkins"  # migration 006 (1.3.0), in the file from 1.4.5: the same
# The tables of one account each (not of a plan), read and written only where the database has them.
ACCOUNT_TABLES = (DAY_TABLE, ACTIVITY_TABLE, CHECKIN_TABLE)
USAGE = (
    "usage: launch.py --export-plans FILE | --export-plans - --packed | --import-plans FILE [--rebind-account]   "
    "(FILE - is stdout or stdin; --database-url-stdin last: another database, its address on stdin's first line)"
)

# The tables in the order a restore writes them (each child after its plan), with their columns and keys.
COLUMNS: Dict[str, Tuple[str, ...]] = {
    "plans": (
        "plan_id",
        "account_fp",
        "status",
        "current_version",
        "race_date",
        "created_at",
        "updated_at",
        "activated_at",
        "ended_at",
    ),
    "plan_versions": ("plan_id", "version", "rules_version", "inputs", "body", "content_hash", "created_at"),
    "plan_workouts": (
        "plan_id",
        "workout_key",
        "version",
        "date_local",
        "role",
        "dto_hash",
        "state",
        "garmin_workout_id",
        "garmin_schedule_id",
        "state_changed_at",
        "linked_activity_id",
        "link_status",
        "link_checked_at",
    ),
    "plan_feedback": ("plan_id", "workout_key", "rpe", "pain", "pain_location", "sharp", "created_at", "updated_at"),
    "plan_changes": (
        "change_id",
        "plan_id",
        "week_start",
        "kind",
        "from_value",
        "to_value",
        "reason",
        "evidence",
        "status",
        "created_at",
        "updated_at",
    ),
    DAY_TABLE: ("account_fp", "day", "rpe", "pain", "pain_location", "sharp", "created_at", "updated_at"),
    ACTIVITY_TABLE: (
        "account_fp",
        "activity_id",
        "day",
        "sport",
        "band",
        "moving_s",
        "rpe",
        "equipment",
        "lengths_override",
        "created_at",
        "updated_at",
    ),
    CHECKIN_TABLE: ("account_fp", "day", *checkin.FIELDS, "created_at", "updated_at"),
}
KEYS: Dict[str, Tuple[str, ...]] = {
    "plans": ("plan_id",),
    "plan_versions": ("plan_id", "version"),
    "plan_workouts": ("plan_id", "workout_key"),
    "plan_feedback": ("plan_id", "workout_key"),
    "plan_changes": ("change_id",),
    DAY_TABLE: ("account_fp", "day"),
    ACTIVITY_TABLE: ("account_fp", "activity_id"),
    CHECKIN_TABLE: ("account_fp", "day"),
}
PLAN_TABLES = ("plans", "plan_versions", "plan_workouts", "plan_feedback", "plan_changes")
JSON_COLUMNS = ("inputs", "body", "from_value", "to_value", "evidence", "lengths_override")


NO_DAY_TABLE = (
    "import: the file has feedback by date and this database has no table for it: update the server to 1.2.5 "
    "or later first"
)
NO_ACTIVITY_TABLE = (
    "import: the file has feedback per activity and this database has no table for it: update the server to "
    "1.4.0 or later first"
)
NO_CHECKIN_TABLE = "import: the file has check-ins and this database has no table for them"
NO_TABLE = {DAY_TABLE: NO_DAY_TABLE, ACTIVITY_TABLE: NO_ACTIVITY_TABLE, CHECKIN_TABLE: NO_CHECKIN_TABLE}


# --- values: to and from the file ---------------------------------------------------------------------------


def _out(value: Any) -> Any:
    """One stored value as JSON: a date as YYYY-MM-DD, a time in UTC (ISO 8601 with +00:00)."""
    if isinstance(value, dt.datetime):
        return value.astimezone(dt.timezone.utc).isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    return value


def _row_out(table: str, row: Mapping[str, Any]) -> Dict[str, Any]:
    out = {}
    for col in COLUMNS[table]:
        value = row.get(col)
        if col in JSON_COLUMNS and isinstance(value, (str, bytes)):
            value = json.loads(value)
        out[col] = _out(value)
    return out


def _sort_key(table: str) -> Callable[[Mapping[str, Any]], Tuple[Any, ...]]:
    return lambda r: tuple(r[k] for k in KEYS[table])  # ids, ISO dates, whole numbers: one type per key column


def document(tables: Mapping[str, List[Mapping[str, Any]]], meta: Mapping[str, Optional[str]]) -> Dict[str, Any]:
    """The export file's content: every table's rows as JSON values, sorted by their keys. `tables` holds an
    ACCOUNT_TABLES table only when the store has it; `meta` the READ_KEYS the database has."""
    import version

    now = dt.datetime.now(dt.timezone.utc)
    doc: Dict[str, Any] = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "exported_at": _out(now.replace(microsecond=0)),
        "server_version": version.VERSION,
        "meta": {k: meta.get(k) for k in META_KEYS},
    }
    if meta.get(ps.META_MISMATCH) == "yes":
        doc["meta"][ps.META_ACCOUNT] = None
    for table in COLUMNS:
        if table in tables:
            rows = _kept(table, tables[table], now)
            doc[table] = sorted((_row_out(table, r) for r in rows), key=_sort_key(table))
    return doc


def _kept(table: str, rows: List[Any], now: dt.datetime) -> List[Any]:
    """The rows the retention still allows: no check-in past its 90 days, whatever the file or the table holds."""
    return [r for r in rows if r["day"] >= checkin.cutoff(now)] if table == CHECKIN_TABLE else rows


class _Bad(ValueError):
    """A value that fails its check; caught and named by table, row and column (never the value)."""


def _date(value: Any) -> dt.date:
    if not isinstance(value, str) or len(value) != 10:
        raise _Bad()
    return dt.date.fromisoformat(value)


def _time(value: Any) -> dt.datetime:
    if not isinstance(value, str) or len(value) > 40:
        raise _Bad()
    out = dt.datetime.fromisoformat(value)
    if out.tzinfo is None:
        raise _Bad()
    return out.astimezone(dt.timezone.utc)


def _whole(low: int, high: int) -> Callable[[Any], int]:
    def check(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise _Bad()
        return value

    return check


def _one_of(choices: Sequence[str]) -> Callable[[Any], str]:
    def check(value: Any) -> str:
        if not isinstance(value, str) or value not in choices:
            raise _Bad()
        return value

    return check


def _match(pattern: Any) -> Callable[[Any], str]:
    def check(value: Any) -> str:
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise _Bad()
        return value

    return check


def _flag(value: Any) -> bool:
    if not isinstance(value, bool):
        raise _Bad()
    return value


def _obj(value: Any) -> Dict[str, Any]:
    """A JSON object of plain values, as a fresh copy (the store never shares it with the caller's file)."""
    if not isinstance(value, dict):
        raise _Bad()
    text = json.dumps(value, sort_keys=True, allow_nan=False)
    if len(text.encode("utf-8")) > ps.MAX_JSON_BYTES:
        raise _Bad()
    return dict(json.loads(text))


def _workout_key(value: Any) -> str:
    if not ps.key_ok(value):
        raise _Bad()
    return str(value)


def _or_none(check: Callable[[Any], Any]) -> Callable[[Any], Any]:
    return lambda value: None if value is None else check(value)


def _checkin(name: str) -> Callable[[Any], Any]:
    return lambda value: checkin.check_field(name, value)


def _same(check: Callable[[Any], Any]) -> Callable[[Any], Any]:
    """activity_feedback's own check, and the value only when it is already in the check's form (order too)."""

    def run(value: Any) -> Any:
        got = check(value)
        if got != value:
            raise _Bad()
        return got

    return run


_VERSION = _whole(1, 1_000_000)
_FEEDBACK = {
    "rpe": _or_none(_whole(1, 10)),
    "pain": _or_none(_whole(0, 10)),
    "pain_location": _or_none(_one_of(ps.PAIN_LOCATIONS)),
    "sharp": _flag,
    "created_at": _time,
    "updated_at": _time,
}
CHECKS: Dict[str, Dict[str, Callable[[Any], Any]]] = {
    "plans": {
        "plan_id": ps.check_plan_id,
        "account_fp": _match(ps.FP_RE),
        "status": _one_of(ps.STATUSES),
        "current_version": _whole(0, 1_000_000),
        "race_date": _date,
        "created_at": _time,
        "updated_at": _time,
        "activated_at": _or_none(_time),
        "ended_at": _or_none(_time),
    },
    "plan_versions": {
        "plan_id": ps.check_plan_id,
        "version": _VERSION,
        "rules_version": _whole(1, 999),
        "inputs": _obj,
        "body": _obj,
        "content_hash": _match(ps.HASH_RE),
        "created_at": _time,
    },
    "plan_workouts": {
        "plan_id": ps.check_plan_id,
        "workout_key": _workout_key,
        "version": _VERSION,
        "date_local": _date,
        "role": _match(ps.ROLE_RE),
        "dto_hash": _match(ps.HASH_RE),
        "state": _one_of(ps.WORKOUT_STATES),
        "garmin_workout_id": _or_none(_whole(1, ps.MAX_GARMIN_ID)),
        "garmin_schedule_id": _or_none(_whole(1, ps.MAX_GARMIN_ID)),
        "state_changed_at": _time,
        "linked_activity_id": _or_none(_whole(1, ps.MAX_GARMIN_ID)),
        "link_status": _or_none(_one_of(ps.LINK_STATUSES)),
        "link_checked_at": _or_none(_time),
    },
    "plan_feedback": {"plan_id": ps.check_plan_id, "workout_key": _workout_key, **_FEEDBACK},
    "plan_changes": {
        "change_id": ps.check_change_id,
        "plan_id": ps.check_plan_id,
        "week_start": _date,
        "kind": _one_of(ps.CHANGE_KINDS),
        "from_value": _obj,
        "to_value": _obj,
        "reason": _match(ps._REASON_RE),  # plan_store's own check: printable ASCII, at most 400 characters
        "evidence": _obj,
        "status": _one_of(ps.CHANGE_STATUSES),
        "created_at": _time,
        "updated_at": _time,
    },
    DAY_TABLE: {"account_fp": _match(ps.FP_RE), "day": _date, **_FEEDBACK},
    ACTIVITY_TABLE: {
        "account_fp": _match(ps.FP_RE),
        "activity_id": _whole(1, af.ACTIVITY_ID_MAX),
        "day": _or_none(_date),
        "sport": _one_of(af.SPORTS),
        "band": _or_none(_one_of(af.BANDS)),
        "moving_s": _or_none(_whole(1, af.MOVING_MAX_S)),
        "rpe": _whole(1, 10),
        "equipment": _or_none(_same(af.check_equipment)),  # null: never given; []: no equipment used
        "lengths_override": _same(af.check_lengths),
        "created_at": _time,
        "updated_at": _time,
    },
    CHECKIN_TABLE: {
        "account_fp": _match(ps.FP_RE),
        "day": _date,
        **{name: _checkin(name) for name in checkin.FIELDS},
        "created_at": _time,
        "updated_at": _time,
    },
}


def _checked_rows(table: str, rows: Any) -> List[Dict[str, Any]]:
    if not isinstance(rows, list):
        raise ImportRefused(f"plans file: {table} is not a list")
    out, seen = [], set()
    for n, row in enumerate(rows, 1):
        if not isinstance(row, dict) or set(row) != set(COLUMNS[table]):
            raise ImportRefused(f"plans file: {table} row {n} does not have the columns of {table}")
        clean = {}
        for col in COLUMNS[table]:
            try:
                clean[col] = CHECKS[table][col](row[col])
            except (ValueError, TypeError, OverflowError):
                raise ImportRefused(f"plans file: {table} row {n}: {col} is not valid") from None
        if table == CHECKIN_TABLE:
            try:
                checkin.check_record(clean)
            except checkin.CheckinError:
                raise ImportRefused(f"plans file: {table} row {n}: pain, its place and sharp do not fit") from None
        key = tuple(clean[k] for k in KEYS[table])
        if key in seen:
            raise ImportRefused(f"plans file: {table} row {n} repeats the key of an earlier row")
        seen.add(key)
        out.append(clean)
    return out


def check_document(doc: Any) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, Optional[str]]]:
    """(tables, meta) of an export file, every value checked and parsed (dates, UTC times); ImportRefused with
    a fixed text otherwise. An ACCOUNT_TABLES table is in `tables` only when the file has it."""
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise ImportRefused("plans file: not an export of this server (format)")
    if doc.get("format_version") != FORMAT_VERSION:
        raise ImportRefused(f"plans file: format version is not {FORMAT_VERSION} (a newer server wrote it?)")
    meta_in = doc.get("meta")
    if not isinstance(meta_in, dict):
        raise ImportRefused("plans file: meta is missing")
    meta: Dict[str, Optional[str]] = {}
    for key, pattern in ((ps.META_SALT, ps.HASH_RE), (ps.META_INSTALL_TAG, _TAG_RE), (ps.META_ACCOUNT, ps.FP_RE)):
        value = meta_in.get(key)
        if value is not None and not (isinstance(value, str) and pattern.fullmatch(value)):
            raise ImportRefused(f"plans file: meta {key} is not valid")
        meta[key] = value
    missing = [t for t in PLAN_TABLES if t not in doc]
    if missing:
        raise ImportRefused(f"plans file: {missing[0]} is missing")
    tables = {t: _checked_rows(t, doc[t]) for t in PLAN_TABLES}
    for table in ACCOUNT_TABLES:
        if table in doc:
            tables[table] = _checked_rows(table, doc[table])
    plans = {p["plan_id"] for p in tables["plans"]}
    for table in PLAN_TABLES[1:]:
        if any(r["plan_id"] not in plans for r in tables[table]):
            raise ImportRefused(f"plans file: a row of {table} belongs to no plan in the file")
    actives = [p["account_fp"] for p in tables["plans"] if p["status"] == "active"]
    if len(actives) != len(set(actives)):
        raise ImportRefused("plans file: two active plans of one account")
    if _accounts(tables) and meta[ps.META_SALT] is None:
        raise ImportRefused("plans file: rows without the salt their account was made with (meta fp_salt)")
    return tables, meta


def _accounts(tables: Mapping[str, List[Dict[str, Any]]]) -> Set[str]:
    out = {p["account_fp"] for p in tables["plans"]}
    for table in ACCOUNT_TABLES:
        out |= {d["account_fp"] for d in tables.get(table, [])}
    return out


def _plan_accounts(tables: Mapping[str, List[Dict[str, Any]]], new_fp: str) -> None:
    for row in tables["plans"]:
        row["account_fp"] = new_fp
    for table in ACCOUNT_TABLES:
        for row in tables.get(table, []):
            row["account_fp"] = new_fp


def _keep_account(tables: Dict[str, List[Dict[str, Any]]], fp: str) -> None:
    """Leave out every row that does not belong to account `fp` (its plans and their rows, its feedback by date
    and per activity)."""
    plans = {p["plan_id"] for p in tables["plans"] if p["account_fp"] == fp}
    for table in PLAN_TABLES:
        tables[table] = [r for r in tables[table] if r["plan_id"] in plans]
    for table in ACCOUNT_TABLES:
        if table in tables:
            tables[table] = [r for r in tables[table] if r["account_fp"] == fp]


def _rebind(tables: Dict[str, List[Dict[str, Any]]], meta: Mapping[str, Optional[str]], account: str) -> None:
    """--rebind-account: the file's rows move to the database's account. A file of several accounts moves only
    the rows of its own history index's account (meta account_fp); the rows of the others are left out."""
    if len(_accounts(tables)) > 1:
        own = meta.get(ps.META_ACCOUNT)
        if own is None or own not in _accounts(tables):
            raise ImportRefused(
                "import: the file has rows of several Garmin accounts and does not say which one is its server's "
                "(meta account_fp), so --rebind-account cannot pick one. Import it without --rebind-account into "
                "a new database before the server first starts there"
            )
        _keep_account(tables, own)
    _plan_accounts(tables, account)


def resolve_accounts(
    tables: Dict[str, List[Dict[str, Any]]],
    meta: Mapping[str, Optional[str]],
    target: Mapping[str, Optional[str]],
    rebind: bool,
) -> Dict[str, str]:
    """Check the file's accounts against the database's meta (`target`: its fp_salt, plan_install_tag and
    account_fp), rebind the rows when asked (_rebind: it may leave rows out), and return the meta values the
    import adds (only keys the database does not have). ImportRefused when the rows would not belong to the
    database's account."""
    salt, have_salt = meta.get(ps.META_SALT), target.get(ps.META_SALT)
    account, accounts = target.get(ps.META_ACCOUNT), _accounts(tables)
    if rebind:
        if not account:
            raise ImportRefused(
                "import: --rebind-account needs the account of this database's history index; it is set once "
                "the history worker has indexed a day (wait for it, then run this again)"
            )
        _rebind(tables, meta, account)
    elif have_salt and salt and have_salt != salt:
        raise ImportRefused(
            "import: this database has another fingerprint salt (another install, or the server already used "
            "this new database): run it again with --rebind-account to move the rows to this database's account"
        )
    elif account and accounts and account not in accounts:
        raise ImportRefused("import: the file's rows belong to another Garmin account than this database's")
    add = {}
    if not have_salt and salt and not rebind:
        add[ps.META_SALT] = salt
    tag = meta.get(ps.META_INSTALL_TAG)
    if tag and not target.get(ps.META_INSTALL_TAG):
        add[ps.META_INSTALL_TAG] = tag
    return add


def _new_actives(tables: Mapping[str, List[Dict[str, Any]]], have: Set[str], active_accounts: Set[str]) -> None:
    """ImportRefused when an active plan of the file (not in the database yet) meets another active plan of
    its account in the database (one active plan per account)."""
    for p in tables["plans"]:
        if p["status"] == "active" and p["plan_id"] not in have and p["account_fp"] in active_accounts:
            raise ImportRefused(
                "import: the database already has another active plan of this account; stop one of them first"
            )


# --- the two stores -------------------------------------------------------------------------------------------


def _is_memory(store: Any) -> bool:
    return isinstance(store, ps.MemoryPlanStore)


def _memory_tables(store: ps.MemoryPlanStore) -> Dict[str, List[Mapping[str, Any]]]:
    tables: Dict[str, List[Mapping[str, Any]]] = {
        "plans": list(store.plans.values()),
        "plan_versions": list(store.versions.values()),
        "plan_workouts": list(store.workout_rows.values()),
        "plan_feedback": list(store.feedback_rows.values()),
        "plan_changes": list(store.changes.values()),
    }
    days = getattr(store, "day_feedback_rows", None)  # 1.2.5: keyed (account_fp, day)
    if isinstance(days, dict):
        tables[DAY_TABLE] = [{**r, "account_fp": fp, "day": day} for (fp, day), r in days.items()]
    acts = getattr(store, "activity_feedback_rows", None)  # 1.4.0: keyed (account_fp, activity_id)
    if isinstance(acts, dict):
        tables[ACTIVITY_TABLE] = [{**r, "account_fp": fp, "activity_id": aid} for (fp, aid), r in acts.items()]
    checkins = getattr(store, "checkin_rows", None)  # keyed as MemoryCheckinStore.rows (tests)
    if isinstance(checkins, dict):
        tables[CHECKIN_TABLE] = [{**r, "account_fp": fp, "day": day} for (fp, day), r in checkins.items()]
    return tables


# Each ACCOUNT_TABLES table's rows in MemoryPlanStore: its attribute, and the second key column.
_MEMORY_HOMES = {
    DAY_TABLE: ("day_feedback_rows", "day"),
    ACTIVITY_TABLE: ("activity_feedback_rows", "activity_id"),
    CHECKIN_TABLE: ("checkin_rows", "day"),
}


def _pg_has(store: ps.PgPlanStore, c: Any, table: str) -> bool:
    return store._rows(c, "SELECT to_regclass(%s)", (f"{ps.SCHEMA}.{table}",))[0][0] is not None


def _pg_tables(store: ps.PgPlanStore) -> Tuple[Dict[str, List[Mapping[str, Any]]], Dict[str, Optional[str]]]:
    with store.transaction() as c:
        # One snapshot of every table, read only.
        store._rows(c, "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        names = list(PLAN_TABLES) + [t for t in ACCOUNT_TABLES if _pg_has(store, c, t)]
        tables: Dict[str, List[Mapping[str, Any]]] = {}
        for table in names:
            cols = COLUMNS[table]
            rows = store._rows(
                c, f"SELECT {', '.join(cols)} FROM {ps.SCHEMA}.{table} ORDER BY {', '.join(KEYS[table])}"
            )
            tables[table] = [dict(zip(cols, r)) for r in rows]
        got = store._rows(c, f"SELECT key, value FROM {ps.SCHEMA}.meta WHERE key = ANY(%s)", (list(READ_KEYS),))
    return tables, {str(k): str(v) for k, v in got}


def export_data(store: Any) -> Dict[str, Any]:
    """The export file's content (document) of a MemoryPlanStore or a PgPlanStore."""
    if _is_memory(store):
        with store._lock:
            return document(_memory_tables(store), {k: store.meta.get(k) for k in READ_KEYS})
    tables, meta = _pg_tables(store)
    return document(tables, meta)


def _memory_import(
    store: ps.MemoryPlanStore, tables: Dict[str, List[Dict[str, Any]]], meta: Mapping[str, Optional[str]], rebind: bool
) -> Dict[str, int]:
    with store._lock:
        homes_of: Dict[str, Any] = {t: getattr(store, a, None) for t, (a, _k) in _MEMORY_HOMES.items()}
        for table in ACCOUNT_TABLES:
            if tables.get(table) and not isinstance(homes_of[table], dict):
                raise ImportRefused(NO_TABLE[table])
        target = {k: store.meta.get(k) for k in (ps.META_SALT, ps.META_INSTALL_TAG, ps.META_ACCOUNT)}
        add_meta = resolve_accounts(tables, meta, target, rebind)
        active = {r["account_fp"] for r in store.plans.values() if r["status"] == "active"}
        _new_actives(tables, set(store.plans), active)
        homes: Dict[str, Tuple[Dict[Any, Dict[str, Any]], Callable[[Dict[str, Any]], Any]]] = {
            "plans": (store.plans, lambda r: r["plan_id"]),
            "plan_versions": (store.versions, lambda r: (r["plan_id"], r["version"])),
            "plan_workouts": (store.workout_rows, lambda r: (r["plan_id"], r["workout_key"])),
            "plan_feedback": (store.feedback_rows, lambda r: (r["plan_id"], r["workout_key"])),
            "plan_changes": (store.changes, lambda r: r["change_id"]),
        }
        added: Dict[str, int] = {}
        for table, rows in tables.items():
            for row in rows:
                if table in ACCOUNT_TABLES:
                    rows_home = homes_of[table]
                    assert isinstance(rows_home, dict)
                    second = _MEMORY_HOMES[table][1]
                    key: Any = (row["account_fp"], row[second])
                    if key not in rows_home:
                        rows_home[key] = {k: v for k, v in row.items() if k != "account_fp"}
                        added[table] = added.get(table, 0) + 1
                    continue
                home, key_of = homes[table]
                key = key_of(row)
                if key not in home:
                    home[key] = dict(row)
                    added[table] = added.get(table, 0) + 1
        for k, v in add_meta.items():
            store.meta.setdefault(k, v)
    return added


def _pg_import(
    store: ps.PgPlanStore, tables: Dict[str, List[Dict[str, Any]]], meta: Mapping[str, Optional[str]], rebind: bool
) -> Dict[str, int]:
    jsonb = store._Jsonb
    added: Dict[str, int] = {}
    with store.transaction() as c:
        # One import at a time, and no meta change under it.
        store._rows(c, f"LOCK TABLE {ps.SCHEMA}.meta, {ps.SCHEMA}.plans IN SHARE ROW EXCLUSIVE MODE")
        for table in ACCOUNT_TABLES:
            if tables.get(table) and not _pg_has(store, c, table):
                raise ImportRefused(NO_TABLE[table])
        got = store._rows(
            c,
            f"SELECT key, value FROM {ps.SCHEMA}.meta WHERE key = ANY(%s)",
            ([ps.META_SALT, ps.META_INSTALL_TAG, ps.META_ACCOUNT],),
        )
        add_meta = resolve_accounts(tables, meta, {str(k): str(v) for k, v in got}, rebind)
        ids = [p["plan_id"] for p in tables["plans"]]
        have = {r[0] for r in store._rows(c, f"SELECT plan_id FROM {ps.SCHEMA}.plans WHERE plan_id = ANY(%s)", (ids,))}
        active = {r[0] for r in store._rows(c, f"SELECT account_fp FROM {ps.SCHEMA}.plans WHERE status = 'active'")}
        _new_actives(tables, have, active)
        for k, v in add_meta.items():
            store._rows(
                c, f"INSERT INTO {ps.SCHEMA}.meta (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING", (k, v)
            )
        for table, rows in tables.items():
            cols = COLUMNS[table]
            sql = (
                f"INSERT INTO {ps.SCHEMA}.{table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) "
                f"ON CONFLICT ({', '.join(KEYS[table])}) DO NOTHING RETURNING 1"
            )
            for row in rows:
                values = tuple(jsonb(row[k]) if k in JSON_COLUMNS else row[k] for k in cols)
                if store._rows(c, sql, values):
                    added[table] = added.get(table, 0) + 1
    return added


def import_data(store: Any, doc: Any, *, rebind: bool = False) -> Dict[str, Tuple[int, int]]:
    """Add the file's rows the store does not have; {table: (added, rows in the file)}: a row --rebind-account
    leaves out counts as not added, and so does a check-in past its 90 days. ImportRefused (and nothing changed) when the file or the accounts do not
    allow it."""
    tables, meta = check_document(doc)
    sizes = {t: len(rows) for t, rows in tables.items()}
    now = dt.datetime.now(dt.timezone.utc)
    tables = {t: _kept(t, rows, now) for t, rows in tables.items()}
    if _is_memory(store):
        added = _memory_import(store, tables, meta, rebind)
    else:
        added = _pg_import(store, tables, meta, rebind)
    return {t: (added.get(t, 0), n) for t, n in sizes.items()}


# --- launch.py --export-plans / --import-plans ----------------------------------------------------------------


def summary(counts: Mapping[str, Tuple[int, int]]) -> str:
    """One line of counts, e.g. "plans 2 of 2, plan_versions 5 of 5, ..."."""
    return ", ".join(f"{t} {a} of {n}" for t, (a, n) in counts.items())


def _export(store: Any, path: str, stdout: Any, packed: bool = False) -> str:
    if not store.ready():
        raise ImportRefused("plans export: the plan tables do not exist; nothing to export")
    doc = export_data(store)
    if path == "-":
        # One line, ASCII only: it survives a terminal between the server and the reader (railway ssh).
        text = json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n"
        stdout.write(pack(text) if packed else text)
        stdout.flush()
    else:
        _write(path, json.dumps(doc, sort_keys=True, indent=1) + "\n")
    return "plans export: wrote " + ", ".join(f"{t} {len(doc[t])}" for t in COLUMNS if t in doc)


def cli(
    environ: Mapping[str, str],
    args: Sequence[str],
    *,
    build_store: Optional[Callable[[str], Any]] = None,
    migrate: Optional[Callable[[str], Any]] = None,
    out: Any = None,
    stdout: Any = None,
    stdin: Any = None,
) -> int:
    """`launch.py --export-plans FILE [--packed]` and `--import-plans FILE [--rebind-account]`. Messages go to `out`
    (stderr), the file's JSON to `stdout` only with FILE -. Returns the exit code."""
    out = out or sys.stderr
    flags = list(args)
    other = len(flags) > 2 and flags[-1] == "--database-url-stdin"
    if other:
        flags.pop()
    mode = flags[0] if flags else ""
    rebind = flags[2:] == ["--rebind-account"] and mode == "--import-plans"
    packed = flags == ["--export-plans", "-", "--packed"]
    if len(flags) < 2 or mode not in ("--export-plans", "--import-plans") or (flags[2:] and not (rebind or packed)):
        print(USAGE, file=out)
        return 2
    name, path = mode[2:8], flags[1]
    if other:  # never on a command line, which `ps` shows; without an address, never the server's own database
        dsn = (stdin or sys.stdin).readline(4096).strip()
        if not dsn:
            print(f"plans {name}: no database address on stdin", file=out)
            return 1
    else:
        dsn = (environ.get("DATABASE_URL") or "").strip()
    if not dsn:
        print(f"plans {name}: DATABASE_URL is not set (the plans live in history search's database)", file=out)
        return 1
    try:
        if mode == "--export-plans":
            print(_export((build_store or ps.PgPlanStore)(dsn), path, stdout or sys.stdout, packed), file=out)
            return 0
        doc = _read(path, stdin or sys.stdin)
        check_document(doc)  # a file that fails a check changes nothing, not even the schema
        if migrate is not None:
            migrate(dsn)
        else:
            import history_store

            history_store.PgHistoryStore(dsn).migrate()
        counts = import_data((build_store or ps.PgPlanStore)(dsn), doc, rebind=rebind)
        print(f"plans import: added {summary(counts)}", file=out)
        return 0
    except ImportRefused as exc:
        print(str(exc), file=out)
    except _FileProblem as exc:
        print(f"plans {name}: cannot use the file ({exc})", file=out)
    except Exception as exc:  # noqa: BLE001 - one line, never a value
        print(f"plans {name}: failed ({type(exc).__name__})", file=out)
    return 1
