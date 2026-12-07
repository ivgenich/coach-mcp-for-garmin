"""Check-in tests on PgCheckinStore (COACH_TEST_DATABASE_URL): migration 006 on its own and twice, the merge, the
90 days on write (in the write's transaction) and on read, retention, clear and clear_all, the shared salt, and
no value in a log line. The database is shared with other suites: every test uses its own account (a random
fingerprint) and never drops or forgets anything; history.meta's account keys, which another suite may set,
are left to the memory tests (test_checkin.py): here the binding check is recorded, not enforced.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import logging
import os
import secrets
import unittest
from unittest import mock

import checkin
import checkin_store as cs
import plan_store as ps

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
        self.store.save(self.fp, self.today, {"feel": 4})
        self.assertEqual(self.days(self.fp), [keep, self.today])
        self.assertEqual(self.days(self.other), [gone])
        self.assertGreaterEqual(self.store.retention(), 1)
        self.assertEqual(self.days(self.other), [])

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
