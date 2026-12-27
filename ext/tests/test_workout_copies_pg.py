"""The copies of planned workouts on PgWorkoutCopies (COACH_TEST_DATABASE_URL): migration 009 on its own, twice, and
as history_store's version 9; the same answers as the memory store; the retention; one account never sees another's.
The database is shared with other suites: every test uses accounts of its own (random fingerprints).
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import os
import secrets
import unittest

import analysis_store as ast
import workout_copies as wc

import test_analyze_support as sup
from test_workout_copies import unsaved

DB_URL = os.environ.get("COACH_TEST_DATABASE_URL", "").strip()
HAVE_PSYCOPG = importlib.util.find_spec("psycopg") is not None
TODAY = dt.date(2026, 12, 27)
WORKOUT_ID = 9200000001


@unittest.skipUnless(DB_URL and HAVE_PSYCOPG, "needs psycopg and COACH_TEST_DATABASE_URL (Postgres with pgvector)")
class PgCopies(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = wc.PgWorkoutCopies(DB_URL, today=lambda: TODAY)
        cls.store.migrate()
        cls.store.migrate()  # idempotent

    def setUp(self):
        self.fp, self.other = secrets.token_hex(32), secrets.token_hex(32)
        self.addCleanup(self.clean)

    def clean(self):
        with self.store.transaction() as c:
            self.store._rows(c, f"DELETE FROM {wc.TABLE} WHERE account_fp = ANY(%s)", ([self.fp, self.other],))

    def row(self, days=0, workout_id=WORKOUT_ID, name="Threshold", sport="bike"):
        curated = sup.curate(sup.fixture("ride_zwift_linked")["responses"]["get_workout_by_id"][str(WORKOUT_ID)])
        return wc.make_copy(self.fp, TODAY - dt.timedelta(days=days), workout_id, sport, name, curated)

    def test_the_same_answers_as_the_memory_store(self):
        memory = wc.MemoryWorkoutCopies(today=lambda: TODAY)
        first = [self.row(), self.row(days=1, workout_id=2), self.row(sport="run", workout_id=3)]
        second = [{**self.row(name=None), "steps": {"segments": [{"steps": [{"order": 1}]}]}}]
        for rows in (first, second):
            self.assertEqual(self.store.save(self.fp, rows), memory.save(self.fp, rows))
        for sport in ("bike", "run", "swim"):
            args = (sport, TODAY - dt.timedelta(days=2), TODAY)
            self.assertEqual(unsaved(self.store.find(self.fp, *args)), unsaved(memory.find(self.fp, *args)))
            self.assertEqual(self.store.find(self.other, *args), [])

    def test_a_save_deletes_the_accounts_old_rows_and_stores_none(self):
        old = self.row(days=(TODAY - ast.cutoff(TODAY)).days + 1)
        early = wc.PgWorkoutCopies(DB_URL, today=lambda: TODAY - dt.timedelta(days=30))
        self.assertEqual(early.save(self.fp, [old]), 1)
        self.assertEqual(early.save(self.other, [old]), 1)
        self.assertEqual(self.store.save(self.fp, [old, self.row()]), 1)
        self.assertEqual([r["day"] for r in self.store.find(self.fp, "bike", old["day"], TODAY)], [TODAY])
        self.assertGreaterEqual(self.store.retention(TODAY, only_if_present=True), 1)
        self.assertEqual(self.store.find(self.other, "bike", old["day"], TODAY), [])

    def test_history_search_records_version_9(self):
        import history_store

        history_store.PgHistoryStore(DB_URL).migrate()
        with self.store.transaction() as c:
            rows = self.store._rows(c, "SELECT name FROM history.schema_migrations WHERE version = 9")
        self.assertEqual(rows, [("009_workout_copies.sql",)])
        self.assertIsInstance(wc.beside(ast.PgAnalysisStore(DB_URL)), wc.PgWorkoutCopies)


if __name__ == "__main__":
    unittest.main()
