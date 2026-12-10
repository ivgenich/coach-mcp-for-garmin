"""Stored activity analyses (1.4.0, ANALYSIS_STORE=on): history.activity_analysis in Postgres, or in memory.

One row per (account fingerprint, activity id, rules version): analyze_activity's result cleaned to numbers and
code words (clean_result), the trend numbers (analysis_trend.session_metrics) and the compact numeric extract
the result was derived from (check_extract). A rules-version change re-derives every result from its extract,
without calling Garmin (analysis_jobs.rederive). Off by default: with the switch off nothing here runs, and
analyze_activity stays stateless.

The analyzer (the interface analyze_activity provides, wired once at merge with set_analyzer()):

    Analyzer(
        rules_version: str,                                  # ANALYSIS_RULES_VERSION
        analyze: (client, activity_id: int) -> (answer: dict, extract: dict),   # Garmin calls through `client`
        derive: (extract: dict) -> answer: dict,             # the same rules from the extract alone, no Garmin
    )

`client` is the worker's guarded Garmin client (worker_garmin.GuardedGarmin) or the app's. The extract
(EXTRACT_VERSION 1) is a dict of numbers and fixed code words only:

    {"v": 1, "sport": "run"|"bike"|"swim"|"other", "date": "YYYY-MM-DD" (local start date),
     "type": Garmin's activity type key, "sub_sport": FIT sub-sport or null,
     "seconds", "meters", "avg_hr", "avg_power", "np", "ascent_m", "pool_m": numbers or null,
     "laps": [{"s", "m", "v" (m/s), "p" (W), "hr", "step" (int), "kind" (warmup|interval|active|rest|recovery|
               cooldown|other), "lo", "hi", "tt" (power|speed|hr: the target range's type)}],
     "lengths": [{"lap" (int), "s", "m", "n" (strokes), "stroke" (freestyle|backstroke|breaststroke|butterfly|
                  drill|mixed|im), "cls" (normal|drill|kick|rest|short|long|other), "ov" (the athlete's declared
                  class: normal|fins|drill|rest|kick, or null)}],
     "equipment": [the athlete's declared equipment (activity_feedback.EQUIPMENT); [] declared none] or null
                  (no record, or no equipment given)}

analyze_activity (extract_from) fills it: a lap's "step" is set only when the lap met a planned workout step, its
"kind" is then the step's type, else Garmin's lap intensity; "lo"/"hi" are the step's target range in the lap
metric's unit (W, m/s, bpm); a length's "cls" is the class it starts from before the rules (rest: no distance,
drill: Garmin's drill stroke, else normal), the lengths in order (the first is length 1). "ov" and "equipment"
come from the athlete's log_feedback record (ACTIVITY_FEEDBACK=on), when there was one.

check_extract keeps exactly these keys and values (anything else is dropped, never stored), so no Garmin text can
reach the table. clean_result keeps numbers, booleans and nulls under keys of [a-z0-9_]; a string only under a
code key (CODE_KEYS) and only as a code word ([a-z0-9_.:-], at most 64 characters).

The account is history_store's fingerprint (the salt in history.meta), as for the check-ins and the plans, and
every read and live write first checks that history.meta does not flag another account (AccountRefused).
Retention is the history's: rows older than history_extract.RETENTION_DAYS are deleted on each save and each
trend read (that account's), by retention() at each app start with DATABASE_URL, and by the history worker's
daily sweep; save() writes no row that is itself dated before the retention's first day. HISTORY_FORGET drops the
schema with them, and forget() deletes one activity's rows (log_feedback's clear: an extract may hold the
athlete's declared lengths and equipment). Like checkin_store: one short connection per call (or the
caller's `conn`, the worker job's transaction), every driver error is plan_store.StoreError with a fixed text,
and no log line holds a value, an id or an account.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import datetime as dt
import hmac
import importlib
import json
import logging
import math
import os
import re
import secrets
import threading
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Set, Tuple

import analysis_trend as at
import plan_store as ps

LOG = logging.getLogger("garmin_ext.analysis")

SCHEMA = "history"
TABLE = f"{SCHEMA}.activity_analysis"
SQL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "history_sql", "008_activity_analysis.sql")
MIGRATE_LOCK_ID = 0x636F6163  # history_store.MIGRATE_LOCK_ID
META_SALT = ps.META_SALT
META_ACCOUNT = ps.META_ACCOUNT
META_MISMATCH = ps.META_MISMATCH
FP_RE = re.compile(r"^[0-9a-f]{64}$")
RULES_RE = re.compile(r"^[A-Za-z0-9_.+-]{1,32}$")
CODE_RE = re.compile(r"^[a-z0-9_.:-]{1,64}$")
KEY_RE = re.compile(r"^[a-z0-9_]{1,48}$")
EXTRACT_VERSION = 1
MAX_LAPS = 1000
MAX_LENGTHS = 5000
MAX_DEPTH = 6
MAX_LIST = 2000
RESULT_MAX_BYTES = 256 * 1024
# analyze_activity's module: analyzer() imports it once when nothing is wired yet, and its import calls
# set_analyzer() (the merge wiring). Absent from a build, the backfill waits and get_metric_trend still reads.
ANALYZER_MODULE = "analyze_activity"
StoreError = ps.StoreError

# The keys of clean_result whose string values are code words (flags, reasons, classes, units, dates).
CODE_KEYS = frozenset(
    {
        "rules_version",
        "sport",
        "type",
        "sub_sport",
        "stroke",
        "cls",
        "class",
        "kind",
        "intensity",
        "status",
        "code",
        "flag",
        "flags",
        "missing",
        "reason",
        "unit",
        "date",
        "start",
        "end",
        "basis",
        "level",
        "target_type",
        "source",
        "mode",
        "response_format",
    }
)
SPORTS = ("run", "bike", "swim", "other")
LAP_KINDS = frozenset({"warmup", "interval", "active", "rest", "recovery", "cooldown", "other"})
TARGET_TYPES = frozenset(at.TARGET_TYPES)
LENGTH_STROKES = frozenset(at.STROKES) | {"drill", "mixed", "im"}
LENGTH_CLASSES = frozenset({"normal", "drill", "kick", "rest", "short", "long", "other"})
DECLARED_CLASSES = frozenset({"normal", "fins", "drill", "rest", "kick"})  # activity_feedback.LENGTH_CLASSES
EQUIPMENT = ("fins", "pull_buoy", "paddles", "snorkel", "kickboard")  # activity_feedback.EQUIPMENT, in its order
EXTRACT_NUMBERS = ("seconds", "meters", "avg_hr", "avg_power", "np", "ascent_m", "pool_m")
LAP_NUMBERS = ("s", "m", "v", "p", "hr", "lo", "hi")
LENGTH_NUMBERS = ("s", "m", "n")


class AccountRefused(LookupError):
    """history.meta flags another Garmin account than this one (a fixed text, never a value)."""


# --- the analyzer -------------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Analyzer:
    """analyze_activity's side of the store (module docstring)."""

    rules_version: str
    analyze: Callable[[Any, int], Tuple[Dict[str, Any], Dict[str, Any]]]
    derive: Callable[[Dict[str, Any]], Dict[str, Any]]


_ANALYZER: Dict[str, Optional[Analyzer]] = {"analyzer": None}


def set_analyzer(analyzer: Optional[Analyzer], *, replace: bool = True) -> None:
    """Wire analyze_activity (its module calls this at import, replace=False: an analyzer already wired, a test's,
    stays); None unwires (tests)."""
    if analyzer is not None and not RULES_RE.fullmatch(str(analyzer.rules_version)):
        raise ValueError("analysis: rules_version must match [A-Za-z0-9_.+-]{1,32}")
    if replace or _ANALYZER["analyzer"] is None:
        _ANALYZER["analyzer"] = analyzer


def analyzer() -> Optional[Analyzer]:
    """The wired Analyzer, or None (analyze_activity not in this build: the backfill then waits)."""
    if _ANALYZER["analyzer"] is None:
        with contextlib.suppress(ImportError):
            importlib.import_module(ANALYZER_MODULE)  # its import calls set_analyzer()
    return _ANALYZER["analyzer"]


def rederive_rows(astore: Any, fp: str, analyzer: Analyzer, limit: int, conn: Any = None) -> Dict[str, int]:
    """Re-derive up to `limit` of the account's rows of another rules or metrics version from their extract:
    {"rederived", "deleted", "seen"}. No Garmin call."""
    rows = astore.stale(fp, analyzer.rules_version, at.METRICS_VERSION, limit, conn=conn)
    out = {"rederived": 0, "deleted": 0, "seen": len(rows)}
    for row in rows:
        old = row["rules_version"]
        try:
            answer = row["result"] if old == analyzer.rules_version else analyzer.derive(dict(row["extract"]))
            new = make_row(int(row["activity_id"]), analyzer.rules_version, answer, row["extract"])
        except Exception as exc:  # noqa: BLE001 - an extract the rules cannot read: the scan analyses it again
            LOG.info("analysis: a stored extract could not be re-derived (%s); it is deleted", type(exc).__name__)
            astore.delete(fp, int(row["activity_id"]), old, conn=conn)
            out["deleted"] += 1
            continue
        astore.replace(fp, old, new, conn=conn)
        out["rederived"] += 1
    return out


# --- cleaning ------------------------------------------------------------------------------------------------


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    v = float(value)
    return v if math.isfinite(v) else None


def _int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value < 2**31 else None


def _word(value: Any, allowed: Iterable[str]) -> Optional[str]:
    return value if isinstance(value, str) and value in allowed else None


def _code(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and CODE_RE.fullmatch(value) else None


def _iso(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    try:
        return dt.date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def check_extract(raw: Any) -> Dict[str, Any]:
    """The extract with only its allowed keys and values (module docstring); ValueError without a dict, a
    known sport or a date. Numbers that are not finite become null; unknown words become null."""
    if not isinstance(raw, Mapping):
        raise ValueError("analysis: the extract must be a dict")
    sport = _word(raw.get("sport"), SPORTS)
    day = _iso(raw.get("date"))
    if sport is None or day is None:
        raise ValueError("analysis: the extract needs a sport and a date")
    out: Dict[str, Any] = {"v": EXTRACT_VERSION, "sport": sport, "date": day}
    out["type"] = _code(raw.get("type"))
    out["sub_sport"] = _code(raw.get("sub_sport"))
    for key in EXTRACT_NUMBERS:
        out[key] = _number(raw.get(key))
    laps: List[Dict[str, Any]] = []
    for lap in list(raw.get("laps") or [])[:MAX_LAPS] if isinstance(raw.get("laps"), list) else []:
        if not isinstance(lap, Mapping):
            continue
        row: Dict[str, Any] = {k: _number(lap.get(k)) for k in LAP_NUMBERS}
        row["step"] = _int(lap.get("step"))
        row["kind"] = _word(lap.get("kind"), LAP_KINDS)
        row["tt"] = _word(lap.get("tt"), TARGET_TYPES)
        laps.append(row)
    lengths: List[Dict[str, Any]] = []
    for length in list(raw.get("lengths") or [])[:MAX_LENGTHS] if isinstance(raw.get("lengths"), list) else []:
        if not isinstance(length, Mapping):
            continue
        row = {k: _number(length.get(k)) for k in LENGTH_NUMBERS}
        row["lap"] = _int(length.get("lap"))
        row["stroke"] = _word(length.get("stroke"), LENGTH_STROKES)
        row["cls"] = _word(length.get("cls"), LENGTH_CLASSES)
        row["ov"] = _word(length.get("ov"), DECLARED_CLASSES)
        lengths.append(row)
    out["laps"] = laps
    out["lengths"] = lengths
    equipment = raw.get("equipment")
    out["equipment"] = (
        [e for e in EQUIPMENT if e in {x for x in equipment if isinstance(x, str)}]
        if isinstance(equipment, (list, tuple))
        else None
    )
    return out


def _clean(value: Any, key: str, depth: int) -> Tuple[bool, Any]:
    """(keep, cleaned value) for clean_result."""
    if value is None or isinstance(value, bool):
        return True, value
    if isinstance(value, (int, float)):
        n = _number(value)
        return (True, value) if n is not None else (True, None)
    if isinstance(value, str):
        code = _code(value) if key in CODE_KEYS else None
        return (code is not None), code
    if depth >= MAX_DEPTH:
        return False, None
    if isinstance(value, Mapping):
        out: Dict[str, Any] = {}
        for k, v in value.items():
            if isinstance(k, str) and KEY_RE.fullmatch(k):
                keep, got = _clean(v, k, depth + 1)
                if keep:
                    out[k] = got
        return True, out
    if isinstance(value, (list, tuple)):
        items = []
        for v in list(value)[:MAX_LIST]:
            keep, got = _clean(v, key, depth + 1)
            if keep:
                items.append(got)
        return True, items
    return False, None


def clean_result(answer: Any) -> Dict[str, Any]:
    """analyze_activity's answer with numbers, booleans, nulls and code words only (module docstring).
    ValueError when it is not a dict or is larger than RESULT_MAX_BYTES once cleaned."""
    if not isinstance(answer, Mapping):
        raise ValueError("analysis: the result must be a dict")
    out = _clean(answer, "", 0)[1]
    if len(json.dumps(out, separators=(",", ":")).encode()) > RESULT_MAX_BYTES:
        raise ValueError("analysis: the result is too large to store")
    return dict(out)


# --- rows ----------------------------------------------------------------------------------------------------


def _fp(value: Any) -> str:
    if not isinstance(value, str) or not FP_RE.fullmatch(value):
        raise ValueError("analysis: an account fingerprint is 64 hex characters")
    return value


def _activity(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 2**63:
        raise ValueError("analysis: an activity id is a positive integer")
    return value


def _rules(value: Any) -> str:
    if not isinstance(value, str) or not RULES_RE.fullmatch(value):
        raise ValueError("analysis: a rules version must match [A-Za-z0-9_.+-]{1,32}")
    return value


def _day(value: Any) -> dt.date:
    if not isinstance(value, dt.date) or isinstance(value, dt.datetime):
        raise ValueError("analysis: a day must be a date")
    return value


def _bound(meta: Mapping[str, str], fp: str) -> None:
    if meta.get(META_MISMATCH) == "yes":
        raise AccountRefused("analysis: the stored data belongs to another Garmin account")
    recorded = meta.get(META_ACCOUNT)
    if recorded and not hmac.compare_digest(str(recorded), fp):
        raise AccountRefused("analysis: the stored data belongs to another Garmin account")


def _recorded(meta: Mapping[str, str]) -> Tuple[Optional[str], bool]:
    mismatch = meta.get(META_MISMATCH) == "yes"
    value = meta.get(META_ACCOUNT)
    return (None if mismatch or not (isinstance(value, str) and FP_RE.fullmatch(value)) else value), mismatch


def _profile(profile_id: Any) -> str:
    if isinstance(profile_id, bool) or not isinstance(profile_id, (int, str)) or not str(profile_id).strip():
        raise ValueError("analysis: a Garmin profile id is required")
    return str(profile_id).strip()


def retention_days() -> int:
    import history_extract

    return int(history_extract.RETENTION_DAYS)


def _today() -> dt.date:
    try:
        import status_common as sc

        return sc.today_local(sc.zone())
    except ValueError:  # REPORT_TZ unset (a test, a script): UTC
        return dt.datetime.now(dt.timezone.utc).date()


def cutoff(today: dt.date) -> dt.date:
    """The first day kept: rows dated before it are past the history's retention."""
    return today - dt.timedelta(days=retention_days())


def past_retention(row: Mapping[str, Any], today: dt.date) -> bool:
    """True when `row` (make_row) is dated before the retention's first day: save() stores no such row, so none
    lives on until the next purge."""
    return bool(_day(row["day"]) < cutoff(today))


def make_row(
    activity_id: int, rules_version: str, result: Mapping[str, Any], extract: Mapping[str, Any]
) -> Dict[str, Any]:
    """The row to store for one analysis: the checked extract, the cleaned result and the trend numbers."""
    clean = check_extract(extract)
    return {
        "activity_id": _activity(activity_id),
        "rules_version": _rules(rules_version),
        "day": dt.date.fromisoformat(clean["date"]),
        "sport": clean["sport"],
        "metrics_version": at.METRICS_VERSION,
        "result": clean_result(result),
        "metrics": at.session_metrics(clean),
        "extract": clean,
    }


TREND_FIELDS = ("activity_id", "day", "sport", "rules_version", "metrics_version", "metrics")


class MemoryAnalysisStore:
    """The store over dicts (tests, evals). `today` gives the local date; `meta` is history.meta's keys."""

    def __init__(self, today: Callable[[], dt.date] = _today) -> None:
        self._lock = threading.RLock()
        self._today = today
        self.meta: Dict[str, str] = {}
        self.rows: Dict[Tuple[str, int, str], Dict[str, Any]] = {}
        self.is_ready = True
        self.writes = 0

    def migrate(self) -> None:
        return None

    def ready(self) -> bool:
        return self.is_ready

    @contextlib.contextmanager
    def transaction(self) -> Iterator[Any]:
        with self._lock:
            saved = copy.deepcopy(self.rows)
            try:
                yield self
            except BaseException:
                self.rows = saved
                raise

    def account_fp(self, profile_id: Any) -> str:
        pid = _profile(profile_id)
        with self._lock:
            salt = self.meta.setdefault(META_SALT, secrets.token_hex(32))
        return ps.fingerprint(salt, pid)

    def recorded_account(self) -> Tuple[Optional[str], bool]:
        with self._lock:
            return _recorded(dict(self.meta))

    def _purge(self, fp: Optional[str]) -> int:
        gone = cutoff(self._today())
        keys = [k for k, r in self.rows.items() if r["day"] < gone and (fp is None or k[0] == fp)]
        for key in keys:
            del self.rows[key]
        return len(keys)

    def save(self, account_fp: Any, row: Mapping[str, Any], *, bound: bool = True, conn: Any = None) -> bool:
        """Upsert `row` (make_row) for the account, after deleting its rows past the retention. False, and nothing
        written, when the row itself is dated past the retention (past_retention)."""
        fp = _fp(account_fp)
        with self._lock:
            if bound:
                _bound(self.meta, fp)
            self._purge(fp)
            if past_retention(row, self._today()):
                return False
            key = (fp, _activity(row["activity_id"]), _rules(row["rules_version"]))
            self.rows[key] = copy.deepcopy({**row, "account_fp": fp})
            self.writes += 1
        return True

    def replace(self, account_fp: Any, old_version: str, row: Mapping[str, Any], *, conn: Any = None) -> None:
        """Store `row` and delete the same activity's row of `old_version` (a re-derivation). A row of another
        rules version never overwrites one already stored under row's version (a newer analysis, a live call's
        with its targets): then only the old row goes."""
        fp = _fp(account_fp)
        with self._lock:
            newer = (fp, _activity(row["activity_id"]), _rules(row["rules_version"])) in self.rows
            if old_version == row["rules_version"] or not newer:
                self.save(fp, row, bound=False)
            if old_version != row["rules_version"]:
                self.rows.pop((fp, _activity(row["activity_id"]), _rules(old_version)), None)

    def delete(self, account_fp: Any, activity_id: int, rules_version: str, *, conn: Any = None) -> bool:
        with self._lock:
            return self.rows.pop((_fp(account_fp), _activity(activity_id), _rules(rules_version)), None) is not None

    def forget(self, account_fp: Any, activity_id: int) -> int:
        """Delete the account's rows of one activity, every rules version; the number deleted."""
        fp, aid = _fp(account_fp), _activity(activity_id)
        with self._lock:
            keys = [k for k in self.rows if k[0] == fp and k[1] == aid]
            for key in keys:
                del self.rows[key]
        return len(keys)

    def stored(self, account_fp: Any, activity_ids: Iterable[int], rules_version: str, *, conn: Any = None) -> Set[int]:
        """The ids of `activity_ids` already stored for the account under `rules_version`."""
        fp, rules = _fp(account_fp), _rules(rules_version)
        ids = {_activity(i) for i in activity_ids}
        with self._lock:
            return {k[1] for k in self.rows if k[0] == fp and k[2] == rules and k[1] in ids}

    def trend_rows(self, account_fp: Any, sport: str, first: Any, last: Any) -> List[Dict[str, Any]]:
        """The account's rows of `sport` dated first..last (every rules version), after the retention purge."""
        fp, a, b = _fp(account_fp), _day(first), _day(last)
        with self._lock:
            _bound(self.meta, fp)
            self._purge(fp)
            rows = [
                {f: copy.deepcopy(r[f]) for f in TREND_FIELDS}
                for (f2, _i, _v), r in self.rows.items()
                if f2 == fp and r["sport"] == sport and a <= r["day"] <= b
            ]
        return sorted(rows, key=lambda r: (r["day"], r["activity_id"]))

    def stale(
        self, account_fp: Any, rules_version: str, metrics_version: int, limit: int, *, conn: Any = None
    ) -> List[Dict[str, Any]]:
        """Up to `limit` of the account's rows of another rules or metrics version, with their extract."""
        fp, rules = _fp(account_fp), _rules(rules_version)
        with self._lock:
            rows = [
                copy.deepcopy(r)
                for (f2, _i, v), r in sorted(self.rows.items(), key=lambda kv: (kv[0][1], kv[0][2]))
                if f2 == fp and (v != rules or r["metrics_version"] != metrics_version)
            ]
        return rows[:limit]

    def retention(self, today: Optional[dt.date] = None, *, only_if_present: bool = False) -> int:
        with self._lock:
            gone = cutoff(today or self._today())
            keys = [k for k, r in self.rows.items() if r["day"] < gone]
            for key in keys:
                del self.rows[key]
        return len(keys)


# --- Postgres ------------------------------------------------------------------------------------------------


def _psycopg() -> Tuple[Any, Any]:
    try:
        import psycopg
        from psycopg.types.json import Jsonb
    except ImportError:  # pragma: no cover - only with ANALYSIS_STORE=on in an image without the history packages
        raise StoreError("analysis: psycopg is not installed (build the image with HISTORY=1)") from None
    return psycopg, Jsonb


def _db_error(text: str, exc: BaseException) -> StoreError:
    error = StoreError(text, exc)
    LOG.warning("%s (%s)", text, error.label())
    return error


ROW_COLUMNS = ("activity_id", "rules_version", "day", "sport", "metrics_version", "result", "metrics", "extract")


class PgAnalysisStore:
    """The store on Postgres (psycopg 3); its table comes from 008_activity_analysis.sql (migrate())."""

    def __init__(self, dsn: str, today: Callable[[], dt.date] = _today) -> None:
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValueError("analysis: DATABASE_URL is empty")
        self._dsn = dsn
        self._today = today
        self._psycopg, self._Jsonb = _psycopg()

    def __repr__(self) -> str:  # never the URL
        return "PgAnalysisStore()"

    @contextlib.contextmanager
    def transaction(self) -> Iterator[Any]:
        import jobqueue

        try:
            conn = self._psycopg.connect(
                self._dsn,
                connect_timeout=jobqueue.CONNECT_TIMEOUT_S,
                application_name="coach-mcp-analysis",
                options=jobqueue.pg_options(jobqueue.STATEMENT_TIMEOUT_MS),
            )
        except self._psycopg.Error as exc:
            raise _db_error("analysis: cannot connect to the database", exc) from None
        try:
            with conn:
                yield conn
        except self._psycopg.Error as exc:
            raise _db_error("analysis: database error", exc) from None
        finally:
            conn.close()

    @contextlib.contextmanager
    def _use(self, conn: Any) -> Iterator[Any]:
        if conn is not None:
            yield conn
            return
        with self.transaction() as own:
            yield own

    def _rows(self, conn: Any, sql: str, params: Optional[Tuple[Any, ...]] = None) -> List[Tuple[Any, ...]]:
        try:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return list(cur.fetchall()) if cur.description else []
        except self._psycopg.Error as exc:
            raise _db_error("analysis: database error", exc) from None

    def migrate(self) -> None:
        """008_activity_analysis.sql, under history_store's advisory lock."""
        with open(SQL_FILE, encoding="utf-8") as fh:
            sql = fh.read()
        with self.transaction() as c:
            self._rows(c, "SET LOCAL statement_timeout = '300s'")
            self._rows(c, "SET LOCAL lock_timeout = '120s'")
            self._rows(c, "SELECT pg_advisory_xact_lock(%s)", (MIGRATE_LOCK_ID,))
            self._rows(c, sql)

    def ready(self) -> bool:
        with self.transaction() as c:
            return self._rows(c, "SELECT to_regclass(%s)", (TABLE,))[0][0] is not None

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

    def _purge(self, c: Any, fp: str) -> None:
        self._rows(c, f"DELETE FROM {TABLE} WHERE account_fp = %s AND day < %s", (fp, cutoff(self._today())))

    def _upsert(self, c: Any, fp: str, row: Mapping[str, Any], *, keep_existing: bool = False) -> None:
        """Insert `row`, or update the stored row of its key; keep_existing: leave a stored row as it is."""
        j = self._Jsonb
        conflict = (
            "DO NOTHING"
            if keep_existing
            else "DO UPDATE SET day = EXCLUDED.day, "
            "sport = EXCLUDED.sport, metrics_version = EXCLUDED.metrics_version, result = EXCLUDED.result, "
            "metrics = EXCLUDED.metrics, extract = EXCLUDED.extract, updated_at = now()"
        )
        self._rows(
            c,
            f"INSERT INTO {TABLE} (account_fp, {', '.join(ROW_COLUMNS)}) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
            f"ON CONFLICT (account_fp, activity_id, rules_version) {conflict}",
            (
                fp,
                _activity(row["activity_id"]),
                _rules(row["rules_version"]),
                _day(row["day"]),
                str(row["sport"]),
                int(row["metrics_version"]),
                j(row["result"]),
                j(row["metrics"]),
                j(row["extract"]),
            ),
        )

    def save(self, account_fp: Any, row: Mapping[str, Any], *, bound: bool = True, conn: Any = None) -> bool:
        fp = _fp(account_fp)
        with self._use(conn) as c:
            if bound:
                _bound(self._meta(c), fp)
            self._purge(c, fp)
            if past_retention(row, self._today()):
                return False
            self._upsert(c, fp, row)
        return True

    def replace(self, account_fp: Any, old_version: str, row: Mapping[str, Any], *, conn: Any = None) -> None:
        fp = _fp(account_fp)
        with self._use(conn) as c:
            if not past_retention(row, self._today()):
                # another rules version never overwrites a row already stored under row's (MemoryAnalysisStore)
                self._upsert(c, fp, row, keep_existing=old_version != row["rules_version"])
            if old_version != row["rules_version"]:
                self._rows(
                    c,
                    f"DELETE FROM {TABLE} WHERE account_fp = %s AND activity_id = %s AND rules_version = %s",
                    (fp, _activity(row["activity_id"]), _rules(old_version)),
                )

    def delete(self, account_fp: Any, activity_id: int, rules_version: str, *, conn: Any = None) -> bool:
        with self._use(conn) as c:
            rows = self._rows(
                c,
                f"DELETE FROM {TABLE} WHERE account_fp = %s AND activity_id = %s AND rules_version = %s RETURNING 1",
                (_fp(account_fp), _activity(activity_id), _rules(rules_version)),
            )
        return bool(rows)

    def forget(self, account_fp: Any, activity_id: int) -> int:
        with self.transaction() as c:
            rows = self._rows(
                c,
                f"DELETE FROM {TABLE} WHERE account_fp = %s AND activity_id = %s RETURNING 1",
                (_fp(account_fp), _activity(activity_id)),
            )
        return len(rows)

    def stored(self, account_fp: Any, activity_ids: Iterable[int], rules_version: str, *, conn: Any = None) -> Set[int]:
        ids = sorted({_activity(i) for i in activity_ids})
        if not ids:
            return set()
        with self._use(conn) as c:
            rows = self._rows(
                c,
                f"SELECT activity_id FROM {TABLE} WHERE account_fp = %s AND rules_version = %s "
                "AND activity_id = ANY(%s)",
                (_fp(account_fp), _rules(rules_version), ids),
            )
        return {int(r[0]) for r in rows}

    def trend_rows(self, account_fp: Any, sport: str, first: Any, last: Any) -> List[Dict[str, Any]]:
        fp, a, b = _fp(account_fp), _day(first), _day(last)
        with self.transaction() as c:
            _bound(self._meta(c), fp)
            self._purge(c, fp)
            rows = self._rows(
                c,
                f"SELECT {', '.join(TREND_FIELDS)} FROM {TABLE} WHERE account_fp = %s AND sport = %s "
                "AND day BETWEEN %s AND %s ORDER BY day, activity_id",
                (fp, str(sport), a, b),
            )
        return [dict(zip(TREND_FIELDS, r)) for r in rows]

    def stale(
        self, account_fp: Any, rules_version: str, metrics_version: int, limit: int, *, conn: Any = None
    ) -> List[Dict[str, Any]]:
        with self._use(conn) as c:
            rows = self._rows(
                c,
                f"SELECT {', '.join(ROW_COLUMNS)} FROM {TABLE} WHERE account_fp = %s "
                "AND (rules_version <> %s OR metrics_version <> %s) ORDER BY activity_id, rules_version LIMIT %s",
                (_fp(account_fp), _rules(rules_version), int(metrics_version), int(limit)),
            )
        return [dict(zip(ROW_COLUMNS, r)) for r in rows]

    def retention(self, today: Optional[dt.date] = None, *, only_if_present: bool = False) -> int:
        gone = cutoff(today or self._today())
        with self.transaction() as c:
            if only_if_present and self._rows(c, "SELECT to_regclass(%s)", (TABLE,))[0][0] is None:
                return 0
            rows = self._rows(c, f"DELETE FROM {TABLE} WHERE day < %s RETURNING 1", (gone,))
        if rows:
            LOG.info("analysis: retention removed %d stored analysis(es)", len(rows))
        return len(rows)


def for_history_store(store: Any) -> Any:
    """The analysis store beside a history store: its `analysis_store` attribute when it has one (the tests'
    memory stores), a PgAnalysisStore on the same database for a PgHistoryStore, else None."""
    attached = getattr(store, "analysis_store", None)
    if attached is not None:
        return attached
    dsn = getattr(store, "_dsn", None)
    if isinstance(dsn, str) and dsn:
        return PgAnalysisStore(dsn)
    return None
