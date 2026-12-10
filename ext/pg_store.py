"""What the four Postgres stores share (plan_store, history_store, checkin_store, analysis_store): the database
error with a fixed text, the connection with jobqueue's limits, one statement, and the meta table's set-default.
Each store keeps its own SQL, its own texts and its own logger, as class attributes of its PgStore subclass (the
tests build stores with object.__new__ and set _dsn and _psycopg, the driver they inject).

Standard library only: jobqueue is imported when a store connects, and the driver is the store's own.
"""

from __future__ import annotations

import contextlib
import logging
from typing import Any, ClassVar, Iterator, List, Optional, Tuple, Type, TypeVar

# pg_advisory_xact_lock's key for every migration of schema history ("coac"): the app, a worker and the
# scheduler never migrate at once. jobqueue, history_store, checkin_store and analysis_store take it from here.
MIGRATE_LOCK_ID = 0x636F6163


class StoreErrorBase(RuntimeError):
    """A database failure, with a fixed text (never the SQL, the values or the URL). `sqlstate` and `cause`
    keep the safe part of the driver's error, the five-character SQLSTATE and the exception class name
    (jobqueue.db_cause), so a log can tell a timeout from a missing table; both are None when the failure did
    not come from the driver. plan_store.StoreError and history_store.StoreError are its two subclasses."""

    def __init__(self, text: str, cause: Optional[BaseException] = None) -> None:
        super().__init__(text)
        if cause is None:
            self.sqlstate: Optional[str] = None
            self.cause: Optional[str] = None
        else:
            import jobqueue

            self.sqlstate, self.cause = jobqueue.db_cause(cause)

    def label(self) -> str:
        """For a log line: "StoreError 57014 QueryCanceled", or the class name alone without a cause."""
        import jobqueue

        return " ".join(x for x in (type(self).__name__, jobqueue.db_cause_label(self.sqlstate, self.cause)) if x)


E = TypeVar("E", bound=StoreErrorBase)


def db_error(error: Type[E], log: logging.Logger, text: str, exc: BaseException) -> E:
    """The `error` for a driver error: the fixed `text` for the caller, and one log line on `log` with the SQLSTATE
    and the class name (no message, no SQL, no values). Raise it `from None`."""
    out = error(text, exc)
    log.warning("%s (%s)", text, out.label())
    return out


def meta_setdefault_sql(schema: str) -> Tuple[str, str]:
    """(store the value unless the key exists and return the stored value in one round trip, read the key's value):
    the second for when another transaction inserted the key after the first statement's snapshot."""
    return (
        f"WITH ins AS (INSERT INTO {schema}.meta (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING "
        f"RETURNING value) SELECT value FROM ins UNION ALL SELECT value FROM {schema}.meta WHERE key = %s "
        "LIMIT 1",
        f"SELECT value FROM {schema}.meta WHERE key = %s",
    )


class PgStore:
    """The connection, one statement and the meta set-default of a store on Postgres (psycopg 3). One short
    connection per transaction(), or the caller's `conn` (_use)."""

    SCHEMA: ClassVar[str] = "history"
    APPLICATION_NAME: ClassVar[str]  # named in pg_stat_activity
    TEXT_CONNECT: ClassVar[str]  # the fixed texts, each with the store's prefix ("plans: ...")
    TEXT_ERROR: ClassVar[str]
    LOG: ClassVar[logging.Logger]
    ERROR: ClassVar[Type[StoreErrorBase]]

    _dsn: str
    _psycopg: Any

    def _db_error(self, text: str, exc: BaseException) -> StoreErrorBase:
        return db_error(self.ERROR, self.LOG, text, exc)

    def _connect(self) -> Any:
        import jobqueue

        try:  # the limits every history connection carries (jobqueue)
            return self._psycopg.connect(
                self._dsn,
                connect_timeout=jobqueue.CONNECT_TIMEOUT_S,
                application_name=self.APPLICATION_NAME,
                options=jobqueue.pg_options(jobqueue.STATEMENT_TIMEOUT_MS),
            )
        except self._psycopg.Error as exc:
            raise self._db_error(self.TEXT_CONNECT, exc) from None

    @contextlib.contextmanager
    def transaction(self) -> Iterator[Any]:
        conn = self._connect()
        try:
            with conn:
                yield conn
        except self._psycopg.Error as exc:
            raise self._db_error(self.TEXT_ERROR, exc) from None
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
        """Run one statement (or, with no params, a whole migration file) and return its rows."""
        try:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return list(cur.fetchall()) if cur.description else []
        except self._psycopg.Error as exc:
            raise self._db_error(self.TEXT_ERROR, exc) from None

    def _meta_setdefault(self, c: Any, key: str, value: str) -> str:
        """Store `value` under `key` in SCHEMA.meta unless the key exists; the stored value."""
        insert, read = meta_setdefault_sql(self.SCHEMA)
        rows = self._rows(c, insert, (key, value, key)) or self._rows(c, read, (key,))
        return str(rows[0][0])
