"""local_db (1.4.1, LOCAL_DB): the stores on one SQLite file.

The shared store contracts run here on the file: test_plan_store's WriteContract and test_activity_feedback's
StoreContract on a store that reads the file again before every call (so every value makes the round trip), and
the memory stores' own suites (test_plan_store, test_checkin, test_analysis_store) on the file stores as the app
builds them. Then what is the local file's own: owner-only file and folder, one transaction per call (a failure
stores nothing), two processes on one file, the shared meta table, the account binding, the JSON form, the
schema version and no value or path in an error or a log line. Standard library only.

    cd ext && python3 -B -m unittest discover -s tests -t tests -p test_local_db.py
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import sqlite3
import stat
import tempfile
import unittest
from unittest import mock

import analysis_store as ast
import checkin_store as cs
import local_db
import plan_store as ps
import test_activity_feedback
import test_analysis_store
import test_checkin
import test_plan_store

UTC = dt.timezone.utc


class TempFile:
    """A fresh database path in a temporary folder of its own (a mixin before the suite and unittest.TestCase)."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "data", "coach-mcp", "coach.db")
        super().setUp()  # type: ignore[misc]


def fresh(store):
    """`store` reading the file again before every call: nothing is answered from the dicts in memory."""
    run = store._run

    def again(fn, args, kwargs):
        if not store._depth:
            store._seen = None
        return run(fn, args, kwargs)

    store._run = again
    return store


def set_meta_by_hand(path, key, value):
    """Write history.meta's key from another connection (as another process would)."""
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))
    finally:
        conn.close()


# --- the shared contracts, on the file -------------------------------------------------------------------------


class PlanContract(TempFile, test_plan_store.WriteContract, unittest.TestCase):
    def make(self):
        self.clock = test_plan_store.Clock()
        return fresh(local_db.SqlitePlanStore(local_db.LocalDB(self.path), clock=self.clock))

    def later(self):
        self.clock.now += dt.timedelta(minutes=1)

    def set_meta(self, key, value):
        set_meta_by_hand(self.path, key, value)


class PlanMemorySuite(TempFile, test_plan_store.MemoryStore):
    """MemoryPlanStore's own tests (they reach into its dicts) on the file store as the app builds it."""

    def make(self):
        self.clock = test_plan_store.Clock()
        return local_db.SqlitePlanStore(local_db.LocalDB(self.path), clock=self.clock)


class ActivityFeedbackContract(TempFile, test_activity_feedback.StoreContract, unittest.TestCase):
    def make(self):
        clock = test_activity_feedback.Clock(dt.datetime(2026, 12, 8, 9, 0, tzinfo=UTC))
        return fresh(local_db.SqlitePlanStore(local_db.LocalDB(self.path), clock=clock))


class CheckinMemorySuite(TempFile, test_checkin.MemoryStore):
    def setUp(self):
        TempFile.setUp(self)
        self.clock = test_checkin.Clock(dt.datetime(2026, 12, 7, 6, 0, tzinfo=UTC))
        self.store = local_db.SqliteCheckinStore(local_db.LocalDB(self.path), self.clock)

    def test_another_account_flagged_refuses_every_read_and_write(self):
        # The memory suite's test sets meta in the dicts, which a refused call reads again from the file: here the
        # keys are written to the file, as the history index or bind_account would.
        fp, other, today = test_checkin.FP, test_checkin.OTHER, test_checkin.TODAY
        self.store.save(fp, today, {"feel": 3})
        self.assertEqual(self.store.recorded_account(), (None, False))
        set_meta_by_hand(self.path, cs.META_ACCOUNT, fp)
        self.assertEqual(self.store.recorded_account(), (fp, False))
        self.store.save(fp, today, {"feel": 4})
        set_meta_by_hand(self.path, cs.META_ACCOUNT, other)
        for call in (
            lambda: self.store.save(fp, today, {"feel": 2}),
            lambda: self.store.checkins(fp, today, today),
            lambda: self.store.clear(fp, today),
            lambda: self.store.clear_all(fp),
        ):
            with self.assertRaises(cs.AccountRefused):
                call()
        set_meta_by_hand(self.path, cs.META_ACCOUNT, fp)
        set_meta_by_hand(self.path, cs.META_MISMATCH, "yes")
        self.assertEqual(self.store.recorded_account(), (None, True))
        with self.assertRaises(cs.AccountRefused):
            self.store.checkins(fp, today, today)
        self.assertEqual(self.store.rows[(fp, today)]["feel"], 4)


class AnalysisMemorySuite(TempFile, test_analysis_store.MemoryStore):
    def setUp(self):
        TempFile.setUp(self)
        self.store = local_db.SqliteAnalysisStore(local_db.LocalDB(self.path), today=lambda: test_analysis_store.TODAY)

    def test_another_account_is_refused(self):
        # As in CheckinMemorySuite: the account keys are written to the file, not to the dicts.
        today = test_analysis_store.TODAY
        set_meta_by_hand(self.path, ast.META_ACCOUNT, test_analysis_store.OTHER)
        with self.assertRaises(ast.AccountRefused):
            self.put(1, today)
        with self.assertRaises(ast.AccountRefused):
            self.store.trend_rows(test_analysis_store.FP, "run", today, today)
        set_meta_by_hand(self.path, ast.META_MISMATCH, "yes")
        with self.assertRaises(ast.AccountRefused):
            self.store.trend_rows(test_analysis_store.FP, "run", today, today)
        self.assertEqual(self.store.recorded_account(), (None, True))


# --- the local file's own rules --------------------------------------------------------------------------------

RACE = dt.date(2027, 4, 4)


class File(TempFile, unittest.TestCase):
    def test_created_owner_only_with_its_folders(self):
        local_db.LocalDB(self.path)
        if os.name == "nt":
            self.skipTest("POSIX modes")
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.path)).st_mode), 0o700)

    def test_an_existing_file_others_can_read_is_made_owner_only(self):
        if os.name == "nt":
            self.skipTest("POSIX modes")
        local_db.LocalDB(self.path)
        os.chmod(self.path, 0o644)
        local_db.LocalDB(self.path)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_a_relative_path_or_a_folder_is_refused(self):
        with self.assertRaises(ValueError):
            local_db.LocalDB("coach.db")
        os.makedirs(self.path)
        with self.assertLogs("garmin_ext.local_db", logging.WARNING), self.assertRaises(ps.StoreError) as cm:
            local_db.LocalDB(self.path)
        self.assertNotIn(self.path, str(cm.exception))

    def test_a_newer_schema_is_refused(self):
        local_db.LocalDB(self.path)
        conn = sqlite3.connect(self.path)
        conn.execute(f"PRAGMA user_version = {local_db.SCHEMA_VERSION + 1}")
        conn.close()
        with self.assertLogs("garmin_ext.local_db", logging.WARNING), self.assertRaises(ps.StoreError) as cm:
            local_db.LocalDB(self.path)
        self.assertEqual(str(cm.exception), local_db.ERR_NEWER)

    def test_the_schema_is_recorded_and_opening_again_changes_nothing(self):
        local_db.LocalDB(self.path)
        local_db.LocalDB(self.path)
        conn = sqlite3.connect(self.path)
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], local_db.SCHEMA_VERSION)
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        conn.close()
        self.assertEqual(names, {"meta", "records"})

    def test_repr_never_shows_the_path(self):
        db = local_db.LocalDB(self.path)
        for obj in (
            db,
            local_db.SqlitePlanStore(db),
            local_db.SqliteCheckinStore(db),
            local_db.SqliteAnalysisStore(db),
        ):
            self.assertNotIn(os.path.basename(self.path), repr(obj))


class Transactions(TempFile, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.db = local_db.LocalDB(self.path)
        self.store = local_db.SqlitePlanStore(self.db)
        self.fp = self.store.account_fp("123")

    def preview(self, store=None, content="a"):
        return (store or self.store).save_preview(
            self.fp, None, RACE, 1, {"race_date": RACE.isoformat()}, {"weeks": []}, test_plan_store.h(content)
        )

    def test_a_failed_call_stores_nothing(self):
        pid, _, _ = self.preview()
        with mock.patch.object(local_db._Durable, "_flush", side_effect=RuntimeError("stop")):
            with self.assertRaises(RuntimeError):
                self.store.save_feedback(pid, "20261202-run", 4)
        self.assertEqual(self.store.feedback(pid), [])  # the dicts were read again from the file
        other = local_db.SqlitePlanStore(local_db.LocalDB(self.path))
        self.assertEqual(other.feedback(pid), [])

    def test_two_processes_see_each_others_writes(self):
        other = local_db.SqlitePlanStore(local_db.LocalDB(self.path))
        self.assertIsNone(other.get_plan(self.fp))
        pid, _, _ = self.preview()
        self.assertEqual(other.get_plan(self.fp)["plan_id"], pid)
        other.move_plan(pid, "active")
        self.assertEqual(self.store.get_plan(self.fp)["status"], "active")

    def test_a_busy_file_is_a_store_error_without_values(self):
        slow = local_db.SqlitePlanStore(self.db)
        slow._conn = sqlite3.connect(self.path, timeout=0.05, isolation_level=None, check_same_thread=False)
        self.addCleanup(slow._conn.close)
        blocker = sqlite3.connect(self.path, isolation_level=None)
        blocker.execute("BEGIN IMMEDIATE")
        self.addCleanup(blocker.close)
        with self.assertLogs("garmin_ext.local_db", logging.WARNING) as logs:
            with self.assertRaises(ps.StoreError) as cm:
                slow.account_fp("123")
        self.assertEqual(str(cm.exception), local_db.ERR_BUSY)
        self.assertNotIn("123", "\n".join(logs.output))
        blocker.execute("ROLLBACK")

    def test_a_record_that_is_not_valid_json_is_a_store_error_without_values(self):
        """A hand edit or a copy cut short: the fixed local-database text, never a raw JSONDecodeError."""
        pid, _, _ = self.preview()
        conn = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(conn.close)
        for broken in ('{"secret-123": ', '["not", "hashable"]'):
            with self.subTest(broken=broken):
                conn.execute("UPDATE records SET value = ? WHERE kind = 'plan.plans'", (broken,))
                if broken.startswith("["):  # a key that cannot be a dict key
                    conn.execute("UPDATE records SET key = ? WHERE kind = 'plan.plans'", (broken,))
                with self.assertLogs("garmin_ext.local_db", logging.WARNING) as logs:
                    with self.assertRaises(ps.StoreError) as cm:
                        fresh(self.store).get_plan(self.fp, pid)
                self.assertEqual(str(cm.exception), local_db.ERR_DB)
                self.assertNotIn("secret", "\n".join(logs.output))
                with self.assertRaises(ps.StoreError):
                    local_db.SqlitePlanStore(local_db.LocalDB(self.path))  # the first read at startup too

    def test_a_record_key_of_the_wrong_shape_is_a_store_error_in_every_table(self):
        """Issue 49: a key that is valid JSON but not what its table uses, at the opening and from a store call."""
        fp, day = "f" * 64, dt.date(2026, 12, 9)
        good = {
            "plan.plans": "p",
            "plan.versions": ("p", 1),
            "plan.workouts": ("p", "k"),
            "plan.tokens": "t",
            "plan.feedback": ("p", "k"),
            "plan.day_feedback": (fp, day),
            "plan.activity_feedback": (fp, 1),
            "plan.changes": "c",
            "checkin.rows": (fp, day),
            "analysis.rows": (fp, 1, "1"),
            "workout.copies": (fp, day.isoformat(), 1),
        }
        now = dt.datetime(2026, 12, 9, tzinfo=UTC)
        calls = {
            local_db.SqlitePlanStore: lambda s: s.get_plan(fp),
            local_db.SqliteCheckinStore: lambda s: s.recorded_account(),
            local_db.SqliteAnalysisStore: lambda s: s.recorded_account(),
            local_db.SqliteWorkoutCopies: lambda s: s.find(fp, "run", day, day),
        }
        self.assertEqual(set(good), {kind for cls in calls for kind in cls._TABLES.values()})
        conn = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(conn.close)
        insert = "INSERT INTO records (kind, key, value) VALUES (?, ?, '{}')"
        for cls, call in calls.items():
            for kind in cls._TABLES.values():
                key = good[kind]
                conn.execute(insert, (kind, local_db.dumps(key)))
                cls(self.db)  # a key of the right shape opens
                conn.execute("DELETE FROM records")
                bad = [5, None, True, 1.5, day, (), ("secret-123",), ("secret-123", None), ("a", 1, "b", 2)]
                if isinstance(key, tuple):
                    bad += ["secret-123", key[:-1], (*key, "secret-123")]
                    for i in range(len(key)):
                        bad += [(*key[:i], wrong, *key[i + 1 :]) for wrong in (None, True, 1.5, now)]
                texts = [local_db.dumps(b) for b in bad] + ['{"~t":"tu","v":"ab"}', '{"~t":"tu","v":{"a":1,"b":2}}']
                for text in texts:
                    with self.subTest(kind=kind, key=text):
                        store = cls(self.db)
                        conn.execute(insert, (kind, text))
                        try:
                            for read in (lambda: call(store), lambda: cls(local_db.LocalDB(self.path))):
                                with self.assertLogs("garmin_ext.local_db", logging.WARNING) as logs:
                                    with self.assertRaises(ps.StoreError) as cm:
                                        read()
                                self.assertEqual(str(cm.exception), local_db.ERR_DB)
                                self.assertEqual(len(logs.output), 1)
                                self.assertNotIn("secret", logs.output[0])
                        finally:
                            conn.execute("DELETE FROM records")

    def test_a_version_key_that_is_a_number_is_a_store_error_from_get_plan(self):
        """Issue 49's own steps: get_plan on a file with the key 5 ended in a raw TypeError."""
        pid, _, _ = self.preview()
        conn = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(conn.close)
        conn.execute("INSERT INTO records (kind, key, value) VALUES ('plan.versions', '5', '{}')")
        with self.assertLogs("garmin_ext.local_db", logging.WARNING) as logs:
            with self.assertRaises(ps.StoreError) as cm:
                self.store.get_plan(self.fp, pid)
        self.assertEqual(str(cm.exception), local_db.ERR_DB)
        self.assertEqual(len(logs.output), 1)

    def test_a_file_cut_short_or_not_a_database_cannot_be_opened(self):
        """Review 1.4.1 N4: local-database.md names this line too ("cannot open the file"), beside
        "database error" for a record the server cannot read."""
        self.preview()
        with open(self.path, "rb") as f:
            head = f.read(1500)
        for name, data in (("cut", head), ("text", b"not a database\n" * 200)):
            with self.subTest(name=name):
                with open(self.path, "wb") as f:
                    f.write(data)
                with self.assertLogs("garmin_ext.local_db", logging.WARNING) as logs:
                    with self.assertRaises(ps.StoreError) as cm:
                        local_db.SqlitePlanStore(local_db.LocalDB(self.path)).account_fp("123")
                self.assertEqual(str(cm.exception), local_db.ERR_OPEN)
                self.assertIn("WARNING:garmin_ext.local_db:local database: cannot open the file (", logs.output[0])

    def test_the_answers_are_copies(self):
        pid, _, _ = self.preview()
        row = self.store.get_plan(self.fp)
        row["status"] = "cancelled"
        row["version_row"]["body"]["weeks"].append(1)
        self.assertEqual(self.store.get_plan(self.fp)["status"], "draft")
        self.assertEqual(self.store.get_plan(self.fp)["version_row"]["body"], {"weeks": []})

    def test_the_three_stores_share_the_salt_and_the_account(self):
        checkins = local_db.SqliteCheckinStore(self.db)
        analyses = local_db.SqliteAnalysisStore(self.db)
        self.assertEqual(checkins.account_fp("123"), self.fp)
        self.assertEqual(analyses.account_fp("123"), self.fp)
        self.store.bind_account("123")
        self.assertEqual(checkins.recorded_account(), (self.fp, False))
        self.assertEqual(analyses.recorded_account(), (self.fp, False))

    def test_only_the_changed_records_are_written(self):
        self.preview()
        statements = []
        conn = self.store._conn
        self.store._conn = mock.Mock(wraps=conn)
        self.store._conn.execute.side_effect = lambda *a: statements.append(a[0]) or conn.execute(*a)
        self.store.get_plan(self.fp)
        self.assertFalse([s for s in statements if s.startswith(("INSERT", "DELETE"))])


class Binding(TempFile, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.store = local_db.SqlitePlanStore(local_db.LocalDB(self.path))

    def test_the_first_account_is_bound_and_another_is_flagged(self):
        self.assertFalse(self.store.account_bound())
        self.assertIsNone(self.store.history_account())
        fp, status = self.store.bind_account(123)
        self.assertEqual((fp, status), (self.store.account_fp("123"), local_db.ACCOUNT_NEW))
        self.assertTrue(self.store.account_bound())
        self.assertEqual(self.store.history_account(), fp)
        self.assertEqual(self.store.bind_account("123"), (fp, local_db.ACCOUNT_OK))
        with self.assertLogs("garmin_ext.local_db", logging.WARNING) as logs:
            self.assertEqual(self.store.bind_account("999"), (fp, local_db.ACCOUNT_MISMATCH))
        self.assertNotIn("999", "\n".join(logs.output))
        self.assertIsNone(self.store.history_account())  # plan_get then shows nothing, as on Postgres
        self.assertIsNone(self.store.bind_account("999") and self.store.history_account())  # still hidden

    def test_the_first_account_signed_in_again_gets_its_data_back(self):
        """Review 1.4.1 C2: the answers tell the user to sign in to the first account again; the flag another
        account set stayed, so that never worked and only deleting the file was left. A's next start clears it:
        A's plans, check-ins and analyses come back, and B is still refused."""
        db = local_db.LocalDB(self.path)
        checkins = local_db.SqliteCheckinStore(db)
        analyses = local_db.SqliteAnalysisStore(db)
        fp, _ = self.store.bind_account("123")
        day = dt.datetime.now(UTC).date()
        checkins.save(fp, day, {"feel": 4})
        other = self.store.account_fp("999")
        with self.assertLogs("garmin_ext.local_db", logging.WARNING):
            self.assertEqual(self.store.bind_account("999")[1], local_db.ACCOUNT_MISMATCH)
        with self.assertRaises(cs.AccountRefused):
            checkins.checkins(fp, day, day)
        with self.assertLogs("garmin_ext.local_db", logging.INFO) as logs:
            self.assertEqual(self.store.bind_account("123"), (fp, local_db.ACCOUNT_OK))
        self.assertEqual(logs.output, ["INFO:garmin_ext.local_db:local database: the first Garmin account is back"])
        self.assertEqual(self.store.history_account(), fp)
        self.assertEqual(local_db.SqlitePlanStore(local_db.LocalDB(self.path)).history_account(), fp)  # in the file
        self.assertEqual(checkins.checkins(fp, day, day)[0]["feel"], 4)
        self.assertEqual(analyses.recorded_account(), (fp, False))
        with self.assertRaises(cs.AccountRefused):
            checkins.save(other, day, {"feel": 1})
        with self.assertLogs("garmin_ext.local_db", logging.WARNING):
            self.assertEqual(self.store.bind_account("999"), (fp, local_db.ACCOUNT_MISMATCH))
        self.assertIsNone(self.store.history_account())

    def test_a_bad_profile_id_is_refused(self):
        for bad in (None, True, "", " ", 1.5):
            with self.subTest(bad=bad), self.assertLogs("garmin_ext.local_db", logging.WARNING):
                with self.assertRaises(ps.StoreError):
                    self.store.bind_account(bad)
        self.assertFalse(self.store.account_bound())


class JsonForm(unittest.TestCase):
    def test_round_trip(self):
        value = {
            "when": dt.datetime(2026, 12, 9, 7, 30, 1, 5, tzinfo=UTC),
            "day": dt.date(2026, 12, 9),
            "pair": ("a", 1),
            "list": [1.5, None, True, {"~t": "dt", "v": "not a time"}],
            "~t": "a key of the data itself",
        }
        self.assertEqual(local_db.loads(local_db.dumps(value)), value)
        self.assertEqual(local_db.dumps(value), local_db.dumps(dict(reversed(list(value.items())))))

    def test_what_cannot_be_stored_is_refused(self):
        for bad in ({1: "x"}, {"s": {1, 2}}, object()):
            with self.subTest(bad=type(bad).__name__), self.assertRaises(TypeError):
                local_db.dumps(bad)


class AppStores(TempFile, unittest.TestCase):
    def test_one_store_of_each_kind_per_file(self):
        with mock.patch.dict(local_db._STORES, clear=True), mock.patch.dict(local_db._DBS, clear=True):
            plans = local_db.store("plan", self.path)
            self.assertIs(local_db.store("plan", self.path), plans)
            self.assertIsInstance(plans, ps.MemoryPlanStore)
            self.assertIsInstance(local_db.store("checkin", self.path), cs.MemoryCheckinStore)
            self.assertIsInstance(local_db.store("analysis", self.path), ast.MemoryAnalysisStore)
            self.assertEqual(len(local_db._DBS), 1)


if __name__ == "__main__":
    unittest.main()
