"""The server's copies of planned workouts (1.4.8, ANALYSIS_STORE=on): history.workout_copies in Postgres, in memory,
or in the local file (local_db.SqliteWorkoutCopies).

Garmin drops a workout a coach's service synced (TrainingPeaks, say) from the calendar once it is done, and
analyze_activity then has no targets to compare the laps with. So the server keeps the numbers of each planned
workout it reads (workout_copy_tools.py says when), one row per account, day and workout id.

Numbers and fixed code words only: check_steps() keeps the step fields analyze_activity reads (STEP_NUMBERS,
STEP_CODES) and refuses the whole workout when one of them is not a plain number or code word, so a copy is never
half of a workout. The workout's name is kept as name_hash(), a hash under the account fingerprint: it can be
compared with an activity's name and does not show it. Someone who has the database and guesses a name can check the
guess, as with any keyed hash whose key lies beside it.

Retention is the stored analyses' (analysis_store.cutoff), on each save and by retention(). Errors and log lines are
as in analysis_store: fixed texts, never a value, an id or an account.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import hmac
import logging
import math
import os
import re
import threading
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import analysis_store as ast
import pg_store
import plan_store as ps

LOG = logging.getLogger("garmin_ext.analysis")

SCHEMA = "history"
TABLE = f"{SCHEMA}.workout_copies"
SQL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "history_sql", "009_workout_copies.sql")

SPORTS = ("run", "bike", "swim", "other")
STEPS_MAX = 300  # steps and repeat groups of one workout
DEPTH_MAX = 4  # repeats inside repeats
SAVE_MAX = 20  # workouts of one save()
_CODE_RE = re.compile(r"[A-Za-z0-9_.:-]{1,40}")
_TARGET_NUMBERS = ("target_value_low", "target_value_high", "target_zone")
_TARGET_CODES = ("target_type", "target_value_unit")
STEP_NUMBERS = (
    "order",
    "end_condition_value",
    "repeat_count",
    *_TARGET_NUMBERS,
    *(f"secondary_{name}" for name in _TARGET_NUMBERS),
)
STEP_CODES = ("type", "end_condition", *_TARGET_CODES, *(f"secondary_{name}" for name in _TARGET_CODES))
COLUMNS = ("day", "workout_id", "sport", "name_hash", "steps")


def check_steps(curated: Any) -> Optional[Dict[str, Any]]:
    """The curated workout (upstream's _curate_workout_details) cut to {"segments": [{"steps": [...]}]} with the
    STEP_NUMBERS and STEP_CODES of each step; None when it has no step or a kept field is not what it should be."""
    segments = curated.get("segments") if isinstance(curated, Mapping) else None
    if not isinstance(segments, list):
        return None
    left = [STEPS_MAX]

    def walk(steps: Any, depth: int) -> List[Dict[str, Any]]:
        if not isinstance(steps, list) or depth > DEPTH_MAX:
            raise ValueError
        out = []
        for step in steps:
            left[0] -= 1
            if left[0] < 0 or not isinstance(step, Mapping):
                raise ValueError
            row: Dict[str, Any] = {}
            for name in STEP_NUMBERS:
                value = step.get(name)
                if value is None:
                    continue
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                    raise ValueError
                row[name] = value
            for name in STEP_CODES:
                value = step.get(name)
                if value is None:
                    continue
                if not isinstance(value, str) or not _CODE_RE.fullmatch(value):
                    raise ValueError
                row[name] = value
            if step.get("steps") is not None:
                row["steps"] = walk(step["steps"], depth + 1)
            out.append(row)
        return out

    try:
        kept = []
        for segment in segments:
            if not isinstance(segment, Mapping):
                return None
            kept.append({"steps": walk(segment.get("steps") or [], 1)})
    except ValueError:
        return None
    return {"segments": kept} if any(s["steps"] for s in kept) else None


def name_hash(account_fp: Any, name: Optional[str]) -> Optional[str]:
    """The hash a workout's name is kept and looked up as; None without a name."""
    if not name:
        return None
    return hmac.new(ast._fp(account_fp).encode(), name.encode("utf-8", "replace"), hashlib.sha256).hexdigest()


def make_copy(account_fp: Any, day: Any, workout_id: Any, sport: Any, name: Optional[str], curated: Any) -> Any:
    """The row of one planned workout, or None when its steps cannot be kept (check_steps)."""
    steps = check_steps(curated)
    if steps is None:
        return None
    return {
        "day": ast._day(day),
        "workout_id": ast._activity(workout_id),
        "sport": sport if sport in SPORTS else "other",
        "name_hash": name_hash(account_fp, name),
        "steps": steps,
    }


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def pick(
    rows: Sequence[Mapping[str, Any]], day: dt.date, workout_id: Optional[int], hashed: Optional[str]
) -> Optional[Mapping[str, Any]]:
    """The copy an activity of `day` did: the one with its workout id (the nearest day's; of two as near, the earlier),
    else the one with its name: that day's only one, or without one that day the only one. Of several of one name and
    day the one read last (saved_at): a coach's edit can reach Garmin as a new workout. None when that does not settle
    it: a day and a sport alone never do."""

    def far(row: Mapping[str, Any]) -> Tuple[int, dt.date]:
        return abs((row["day"] - day).days), row["day"]

    if workout_id is not None:
        same_id = sorted((r for r in rows if r["workout_id"] == workout_id), key=far)
        if same_id:
            return same_id[0]
    if hashed is None:
        return None
    named = [r for r in rows if r["name_hash"] == hashed]
    named = [r for r in named if r["day"] == day] or named
    if len({r["day"] for r in named}) == 1:
        last = max(r["saved_at"] for r in named)
        named = [r for r in named if r["saved_at"] == last]
    return named[0] if len(named) == 1 else None


class MemoryWorkoutCopies:
    """The copies over a dict (tests, and the local file's base)."""

    def __init__(self, today: Callable[[], dt.date] = ast._today) -> None:
        self._lock = threading.RLock()
        self._today = today
        self.rows: Dict[Tuple[str, str, int], Dict[str, Any]] = {}

    def migrate(self) -> None:
        return None

    def save(self, account_fp: Any, rows: Sequence[Mapping[str, Any]]) -> int:
        """Insert or update the rows (make_copy) and delete the account's past the retention; the number stored."""
        fp, gone, done = ast._fp(account_fp), ast.cutoff(self._today()), 0
        saved_at = _now().isoformat()
        with self._lock:
            for key in [k for k, r in self.rows.items() if k[0] == fp and r["day"] < gone]:
                del self.rows[key]
            for row in rows[:SAVE_MAX]:
                if row["day"] >= gone:
                    key = (fp, row["day"].isoformat(), row["workout_id"])
                    self.rows[key] = copy.deepcopy({name: row[name] for name in COLUMNS}) | {"saved_at": saved_at}
                    done += 1
        return done

    def find(self, account_fp: Any, sport: str, first: dt.date, last: dt.date) -> List[Dict[str, Any]]:
        """The account's copies of `sport` planned for first..last, each with saved_at (UTC, as text)."""
        fp = ast._fp(account_fp)
        with self._lock:
            rows = [
                copy.deepcopy(r)
                for k, r in self.rows.items()
                if k[0] == fp and r["sport"] == sport and first <= r["day"] <= last
            ]
        return sorted(rows, key=lambda r: (r["day"], r["workout_id"]))

    def retention(self, today: Optional[dt.date] = None, *, only_if_present: bool = False) -> int:
        gone = ast.cutoff(today or self._today())
        with self._lock:
            keys = [k for k, r in self.rows.items() if r["day"] < gone]
            for key in keys:
                del self.rows[key]
        return len(keys)


class PgWorkoutCopies(pg_store.PgStore):
    """The copies on Postgres (psycopg 3); the table comes from 009_workout_copies.sql (migrate())."""

    SCHEMA = SCHEMA
    APPLICATION_NAME = "coach-mcp-analysis"
    TEXT_CONNECT = "workout copies: cannot connect to the database"
    TEXT_ERROR = "workout copies: database error"
    LOG = LOG
    ERROR = ps.StoreError

    def __init__(self, dsn: str, today: Callable[[], dt.date] = ast._today) -> None:
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValueError("workout copies: DATABASE_URL is empty")
        self._dsn = dsn
        self._today = today
        self._psycopg, self._Jsonb = ast._psycopg()

    def __repr__(self) -> str:  # never the URL
        return "PgWorkoutCopies()"

    def migrate(self) -> None:
        """009_workout_copies.sql, under history_store's advisory lock."""
        with open(SQL_FILE, encoding="utf-8") as fh:
            sql = fh.read()
        with self.transaction() as c:
            self._rows(c, "SET LOCAL lock_timeout = '120s'")
            self._rows(c, "SELECT pg_advisory_xact_lock(%s)", (pg_store.MIGRATE_LOCK_ID,))
            self._rows(c, sql)

    def save(self, account_fp: Any, rows: Sequence[Mapping[str, Any]]) -> int:
        fp, gone = ast._fp(account_fp), ast.cutoff(self._today())
        kept = [r for r in rows[:SAVE_MAX] if r["day"] >= gone]
        with self.transaction() as c:
            self._rows(c, f"DELETE FROM {TABLE} WHERE account_fp = %s AND day < %s", (fp, gone))
            for row in sorted(kept, key=lambda r: (r["day"], r["workout_id"])):  # one order: two saves never deadlock
                self._rows(
                    c,
                    f"INSERT INTO {TABLE} (account_fp, {', '.join(COLUMNS)}) VALUES (%s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (account_fp, day, workout_id) DO UPDATE SET sport = EXCLUDED.sport, "
                    "name_hash = EXCLUDED.name_hash, steps = EXCLUDED.steps, updated_at = now()",
                    (fp, row["day"], row["workout_id"], row["sport"], row["name_hash"], self._Jsonb(row["steps"])),
                )
        return len(kept)

    def find(self, account_fp: Any, sport: str, first: dt.date, last: dt.date) -> List[Dict[str, Any]]:
        with self.transaction() as c:
            rows = self._rows(
                c,
                f"SELECT {', '.join(COLUMNS)}, updated_at FROM {TABLE} WHERE account_fp = %s AND sport = %s "
                "AND day BETWEEN %s AND %s ORDER BY day, workout_id",
                (ast._fp(account_fp), str(sport), first, last),
            )
        return [dict(zip(COLUMNS, r)) | {"saved_at": r[-1].astimezone(dt.timezone.utc).isoformat()} for r in rows]

    def retention(self, today: Optional[dt.date] = None, *, only_if_present: bool = False) -> int:
        gone = ast.cutoff(today or self._today())
        with self.transaction() as c:
            if only_if_present and self._rows(c, "SELECT to_regclass(%s)", (TABLE,))[0][0] is None:
                return 0
            return len(self._rows(c, f"DELETE FROM {TABLE} WHERE day < %s RETURNING 1", (gone,)))


def beside(store: Any) -> Any:
    """The copies kept beside an analysis store: its `workout_copies` when it has one (the local file's store, the
    tests'), PgWorkoutCopies on the same database for a PgAnalysisStore, else None."""
    attached = getattr(store, "workout_copies", None)
    if attached is not None:
        return attached
    dsn = getattr(store, "_dsn", None)
    return PgWorkoutCopies(dsn) if isinstance(dsn, str) and dsn else None


def migrate_beside(store: Any) -> None:
    """migrate() for the copies beside `store`; nothing without any."""
    copies = beside(store)
    if copies is not None:
        copies.migrate()


def retention_beside(store: Any, *, only_if_present: bool = False) -> int:
    """retention() for the copies beside `store`; 0 without any."""
    copies = beside(store)
    return int(copies.retention(only_if_present=only_if_present)) if copies is not None else 0
