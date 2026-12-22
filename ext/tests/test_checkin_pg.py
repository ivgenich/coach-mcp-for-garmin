"""Check-in tests on PgCheckinStore (COACH_TEST_DATABASE_URL): migration 006 on its own and twice, the merge, the
90 days on write and on read (each in its own transaction), retention, two first saves of one day at once, clear
and clear_all, the shared salt, and no value in a log line. SqlOrder runs without Postgres, on a fake driver that
records the SQL: the save's lock comes before its read, a read deletes before it selects, and the startup's
retention never touches a table that is not there. The database is shared with other suites: every test uses its own account (a random
fingerprint) and never drops or forgets anything; history.meta's account keys, which another suite may set,
are left to the memory tests (test_checkin.py): here the binding check is recorded, not enforced.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import logging
import os
import secrets
import threading
import time
import unittest
from unittest import mock

import checkin
import checkin_store as cs
import plan_store as ps
import red_flag_days as rfd

DB_URL = os.environ.get("COACH_TEST_DATABASE_URL", "").strip()
HAVE_PSYCOPG = importlib.util.find_spec("psycopg") is not None
PG_SKIP = "needs psycopg and COACH_TEST_DATABASE_URL (Postgres with pgvector)"
UTC = dt.timezone.utc


@unittest.skipUnless(DB_URL and HAVE_PSYCOPG, PG_SKIP)
class PgCheckins(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = cs.PgCheckinStore(DB_URL)
        cls.store.migrate()

    def setUp(self):
        self.fp = secrets.token_hex(32)
        self.other = secrets.token_hex(32)
        self.bound = []
        patcher = mock.patch.object(cs, "_bound", lambda meta, fp: self.bound.append((dict(meta), fp)))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._cleanup)
        self.today = dt.datetime.now(UTC).date()

    def _cleanup(self):
        with self.store.transaction() as c:
            self.store._rows(c, "DELETE FROM history.checkins WHERE account_fp = ANY(%s)", ([self.fp, self.other],))

    def put(self, fp, day, feel=3):
        with self.store.transaction() as c:
            self.store._rows(
                c, "INSERT INTO history.checkins (account_fp, day, feel) VALUES (%s, %s, %s)", (fp, day, feel)
            )

    def days(self, fp):
        with self.store.transaction() as c:
            rows = self.store._rows(c, "SELECT day FROM history.checkins WHERE account_fp = %s ORDER BY day", (fp,))
        return [r[0] for r in rows]

    def test_migrate_is_idempotent_and_ready(self):
        self.store.migrate()
        self.store.migrate()
        self.assertTrue(self.store.ready())

    def test_save_merges_and_reads_back(self):
        old, new = self.store.save(self.fp, self.today, {"feel": 2, "legs": "heavy", "symptoms": "nose_throat"})
        self.assertIsNone(old)
        old, new = self.store.save(self.fp, self.today, {"pain": 0})
        self.assertEqual(old["legs"], "heavy")
        self.assertEqual(
            new,
            {"feel": 2, "legs": "heavy", "symptoms": "nose_throat", "pain": 0, "pain_location": "none", "sharp": False},
        )
        (row,) = self.store.checkins(self.fp, self.today, self.today)
        self.assertEqual({f: row[f] for f in checkin.FIELDS}, new)
        self.assertEqual(row["day"], self.today)
        self.assertLessEqual(row["created_at"], row["updated_at"])
        self.assertTrue(self.bound)
        self.assertEqual({fp for _meta, fp in self.bound}, {self.fp})

    def test_nulls_stay_null(self):
        _old, new = self.store.save(self.fp, self.today, {"feel": 5})
        (row,) = self.store.checkins(self.fp, self.today, self.today)
        for name in ("legs", "symptoms", "pain", "pain_location", "sharp"):
            self.assertIsNone(row[name])
        self.assertEqual(new["feel"], 5)

    def test_ninety_days_on_write_and_read(self):
        gone = checkin.cutoff(dt.datetime.now(UTC)) - dt.timedelta(days=1)
        keep = checkin.cutoff(dt.datetime.now(UTC))
        self.put(self.fp, gone)
        self.put(self.fp, keep)
        self.put(self.other, gone)
        self.assertEqual([r["day"] for r in self.store.checkins(self.fp, gone, self.today)], [keep])
        self.assertEqual(self.days(self.fp), [keep])  # the read deleted the account's old row
        self.assertEqual(self.days(self.other), [gone])
        self.put(self.fp, gone)
        self.store.save(self.fp, self.today, {"feel": 4})
        self.assertEqual(self.days(self.fp), [keep, self.today])
        self.assertEqual(self.days(self.other), [gone])
        self.assertGreaterEqual(self.store.retention(only_if_present=True), 1)
        self.assertEqual(self.days(self.other), [])

    def test_two_first_saves_of_one_day_keep_both_fields(self):
        # A first save holds the day's lock and has written its row, not yet committed; a second first save of the
        # same day must wait and merge into it (SELECT ... FOR UPDATE alone sees no row and would overwrite it).
        done = {}

        def second():
            done["result"] = self.store.save(self.fp, self.today, {"feel": 2})

        with self.store.transaction() as c:
            self.store._lock_day(c, self.fp, self.today)
            self.store._rows(
                c,
                "INSERT INTO history.checkins (account_fp, day, legs) VALUES (%s, %s, %s)",
                (self.fp, self.today, "heavy"),
            )
            thread = threading.Thread(target=second, daemon=True)
            thread.start()
            time.sleep(0.5)
            self.assertTrue(thread.is_alive())  # waiting on the lock
        thread.join(10)
        old, new = done["result"]
        self.assertEqual(old["legs"], "heavy")  # the answer says "updated"
        (row,) = self.store.checkins(self.fp, self.today, self.today)
        self.assertEqual((row["legs"], row["feel"]), ("heavy", 2))

    def test_a_refused_merge_rolls_back_the_purge(self):
        gone = checkin.cutoff(dt.datetime.now(UTC)) - dt.timedelta(days=3)
        self.put(self.fp, gone)
        with self.assertRaises(checkin.CheckinError):
            self.store.save(self.fp, self.today, {"pain": 6})
        self.assertEqual(self.days(self.fp), [gone])

    def test_newest_first_clear_and_clear_all(self):
        for n in range(3):
            self.store.save(self.fp, self.today - dt.timedelta(days=n), {"feel": 3})
        self.store.save(self.other, self.today, {"feel": 1})
        rows = self.store.checkins(self.fp, self.today - dt.timedelta(days=10), self.today)
        self.assertEqual([r["day"] for r in rows], [self.today - dt.timedelta(days=n) for n in range(3)])
        self.assertTrue(self.store.clear(self.fp, self.today))
        self.assertFalse(self.store.clear(self.fp, self.today))
        self.assertEqual(self.store.clear_all(self.fp), 2)
        self.assertEqual(self.days(self.other), [self.today])

    def test_the_salt_is_the_history_salt(self):
        fp = self.store.account_fp("pg-" + secrets.token_hex(4))
        self.assertRegex(fp, r"^[0-9a-f]{64}$")
        with self.store.transaction() as c:
            (salt,) = self.store._rows(c, "SELECT value FROM history.meta WHERE key = %s", (cs.META_SALT,))[0]
        self.assertEqual(self.store.account_fp("abc"), ps.fingerprint(salt, "abc"))
        recorded, mismatch = self.store.recorded_account()
        self.assertIsInstance(mismatch, bool)
        self.assertTrue(recorded is None or len(recorded) == 64)

    def test_bad_values_never_reach_sql_or_a_log(self):
        with self.assertLogs("garmin_ext", "DEBUG") as logs:
            logging.getLogger("garmin_ext").debug("marker")
            for given in ({"feel": 99}, {"legs": "TEST-ONLY-wobbly"}, {"pain_location": "TEST-ONLY-toe"}):
                with self.assertRaises(ValueError):
                    self.store.save(self.fp, self.today, given)
        self.assertNotIn("TEST-ONLY", "\n".join(logs.output))
        self.assertEqual(self.days(self.fp), [])

    def test_a_database_that_does_not_answer_is_a_fixed_text(self):
        bad = cs.PgCheckinStore("postgresql://coach:TEST-ONLY-pw@127.0.0.1:1/none")
        with self.assertLogs("garmin_ext.checkin", "WARNING") as logs:
            with self.assertRaises(ps.StoreError) as cm:
                bad.checkins(self.fp, self.today, self.today)
        self.assertEqual(str(cm.exception), "check-in: cannot connect to the database")
        self.assertNotIn("TEST-ONLY", "\n".join(logs.output))
        self.assertNotIn(self.fp, "\n".join(logs.output))


class FakeDriver:
    """A psycopg stand-in that records each statement and answers `answers[i]` for statement i (else no rows)."""

    class Error(Exception):
        sqlstate = None

    def __init__(self, answers=None):
        self.sql = []
        self.answers = answers or {}

    def connect(self, dsn, **kwargs):
        driver = self

        class Cursor:
            description = None
            rows = []

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, sql, params=None):
                driver.sql.append(" ".join(sql.split()))
                self.rows = driver.answers.get(len(driver.sql) - 1, [])
                self.description = ("col",) if self.rows else None

            def fetchall(self):
                return self.rows

        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def cursor(self):
                return Cursor()

            def close(self):
                pass

        return Conn()


class SqlOrder(unittest.TestCase):
    """The statements PgCheckinStore sends, in order, on a fake driver (no Postgres needed)."""

    def store(self, answers=None):
        driver = FakeDriver(answers)
        with mock.patch.object(cs, "_psycopg", return_value=driver):
            store = cs.PgCheckinStore("postgresql://coach:TEST-ONLY-pw@127.0.0.1:1/none")
        return store, driver.sql

    def index(self, sql, start):
        return next(i for i, s in enumerate(sql) if s.startswith(start))

    def test_the_save_locks_the_day_before_it_reads(self):
        store, sql = self.store()
        fp = secrets.token_hex(32)
        store.save(fp, dt.date(2026, 12, 7), {"feel": 3})
        lock = self.index(sql, "SELECT pg_advisory_xact_lock(")
        self.assertIn(f"pg_advisory_xact_lock({cs.SAVE_LOCK_CLASS}, hashtext(%s))", sql[lock])
        self.assertLess(lock, self.index(sql, "SELECT feel"))
        self.assertLess(lock, self.index(sql, "INSERT INTO history.checkins"))
        self.assertNotEqual(cs.SAVE_LOCK_CLASS, cs.MIGRATE_LOCK_ID)
        self.assertLess(cs.SAVE_LOCK_CLASS, 2**31)  # an int4 key: the two-key form

    def test_a_read_deletes_the_old_rows_first(self):
        store, sql = self.store()
        store.checkins(secrets.token_hex(32), dt.date(2026, 12, 1), dt.date(2026, 12, 7))
        delete = self.index(sql, "DELETE FROM history.checkins WHERE account_fp = %s AND day < %s")
        self.assertLess(delete, self.index(sql, "SELECT day, feel"))

    def test_the_startup_retention_never_touches_a_missing_table(self):
        store, sql = self.store({0: [(None,)]})
        self.assertEqual(store.retention(only_if_present=True), 0)
        self.assertEqual(sql, ["SELECT to_regclass(%s)"])
        store, sql = self.store({0: [("history.checkins",)], 1: [(1,), (1,)]})
        self.assertEqual(store.retention(only_if_present=True), 2)
        marks = "SELECT key, value FROM history.meta WHERE starts_with(key, %s)"  # red_flag_days.py, 1.4.5
        rows = "DELETE FROM history.checkins WHERE day < %s RETURNING 1"
        self.assertEqual(sql, ["SELECT to_regclass(%s)", rows, marks])
        store, sql = self.store()
        store.retention()
        self.assertEqual(sql, [rows, marks])

    def test_a_red_flag_mark_is_written_and_the_old_ones_go(self):
        fp, today = secrets.token_hex(32), dt.date(2026, 12, 7)
        old = rfd.key(fp, rfd.SOURCE_CHECKIN, dt.date(2026, 12, 1))
        now = rfd.key(fp, rfd.SOURCE_CHECKIN, today)
        store, sql = self.store({1: [(old, "2026-12-01"), (now, "2026-12-07")]})
        store.mark_red_flag(fp, rfd.SOURCE_CHECKIN, today, today)
        self.assertTrue(sql[0].startswith("INSERT INTO history.meta AS m (key, value) VALUES (%s, %s) ON CONFLICT"))
        self.assertEqual(sql[2:], ["DELETE FROM history.meta WHERE key = ANY(%s)"])
        store, sql = self.store({0: [(now, "2026-12-07")]})
        self.assertEqual(store.red_flag_held(fp, today), (rfd.KIND_PAIN,))
        sick = rfd.key(fp, rfd.SOURCE_SYMPTOMS, today)
        store, sql = self.store({0: [(sick, "2026-12-07"), (now, "2026-12-07")]})
        self.assertEqual(store.red_flag_held(fp, today), rfd.KINDS)
        store, sql = self.store({0: [("account_fp", fp)]})
        self.assertFalse(store.red_flag_held(fp, today))


@unittest.skipUnless(DB_URL and HAVE_PSYCOPG, PG_SKIP)
class PgHistoryRunsIt(unittest.TestCase):
    """With HISTORY_SEARCH=on history_store's migrations run 006 too, beside the check-in store's own run."""

    def test_history_migrate_records_version_6(self):
        import history_store

        history_store.PgHistoryStore(DB_URL).migrate()
        cs.PgCheckinStore(DB_URL).migrate()
        with cs.PgCheckinStore(DB_URL).transaction() as c:
            rows = cs.PgCheckinStore(DB_URL)._rows(c, "SELECT name FROM history.schema_migrations WHERE version = 6")
        self.assertEqual(rows, [("006_checkins.sql",)])


if __name__ == "__main__":
    unittest.main()
