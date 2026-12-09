"""Activity feedback (1.4.0, migration 007) on PgPlanStore (COACH_TEST_DATABASE_URL): the store contract of
test_activity_feedback.py against real Postgres, migration 007 run twice, the jsonb and text[] round trip, and
HISTORY_FORGET dropping the table. The database is shared with other suites: each test uses accounts of its own
(random profile ids); only the forget test drops the schema, and it migrates again.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import os
import unittest

import history_store as hs
import plan_store as ps
from test_activity_feedback import SWIM_ID, TODAY, StoreContract

DB_URL = os.environ.get("COACH_TEST_DATABASE_URL", "").strip()
HAVE_PSYCOPG = importlib.util.find_spec("psycopg") is not None
PG_SKIP = "needs psycopg and COACH_TEST_DATABASE_URL (Postgres with pgvector)"


@unittest.skipUnless(DB_URL and HAVE_PSYCOPG, PG_SKIP)
class PostgresStore(StoreContract, unittest.TestCase):
    def make(self):
        self.history = hs.PgHistoryStore(DB_URL)
        self.history.migrate()
        return ps.PgPlanStore(DB_URL)

    def test_migration_007_is_recorded_and_runs_again(self):
        with self.store.transaction() as c:
            with c.cursor() as cur:
                cur.execute("SELECT name FROM history.schema_migrations WHERE version = 7")
                self.assertEqual(cur.fetchall(), [("007_activity_feedback.sql",)])
                cur.execute("SELECT to_regclass('history.activity_feedback')")
                self.assertIsNotNone(cur.fetchone()[0])
        path = dict((n, p) for _v, n, p in hs.migration_files())["007_activity_feedback.sql"]
        with open(path, encoding="ascii") as fh, self.store.transaction() as c:
            with c.cursor() as cur:
                cur.execute(fh.read())  # every statement is idempotent

    def test_lists_round_trip(self):
        lengths = [{"length": n, "class": c} for n, c in ((1, "rest"), (7, "fins"), (300, "drill"))]
        _, row = self.store.save_activity_feedback(
            self.fp, SWIM_ID, self.facts(), rpe=4, equipment=["kickboard", "fins"], lengths_override=lengths
        )
        got = self.store.activity_feedback(self.fp, SWIM_ID)
        self.assertEqual(got["equipment"], ["fins", "kickboard"])
        self.assertEqual(got["lengths_override"], lengths)
        self.assertEqual(got, row)
        self.assertIsInstance(got["updated_at"], dt.datetime)

    def test_history_forget_drops_the_activity_feedback(self):
        self.store.save_activity_feedback(self.fp, SWIM_ID, self.facts(day=TODAY), rpe=5)
        self.history.forget_all()  # HISTORY_FORGET=yes: the schema goes, this table with it
        self.history.migrate()
        self.assertIsNone(self.store.activity_feedback(self.fp, SWIM_ID))


if __name__ == "__main__":
    unittest.main()
