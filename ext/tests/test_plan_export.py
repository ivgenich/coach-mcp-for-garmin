"""plan_export: the plans file, its round trip and its refusals, on MemoryPlanStore and, with
COACH_TEST_DATABASE_URL, on PgPlanStore; the CLI (launch.py --export-plans / --import-plans).

Standard library only for the memory leg; the Postgres leg needs psycopg and a Postgres with pgvector (CI's
service), where history_store's migrations create the plan tables. Every id, salt and number here is made up.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import history_store as hs
import plan_export as pe
import plan_store as ps
import version

DB_URL = os.environ.get("COACH_TEST_DATABASE_URL", "").strip()
HAVE_PSYCOPG = importlib.util.find_spec("psycopg") is not None
PG_SKIP = "needs psycopg and COACH_TEST_DATABASE_URL (Postgres with pgvector)"
EXT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROFILE = "4242"
OTHER = "5151"
RACE = dt.date(2027, 3, 7)
OTHER_RACE = dt.date(2026, 10, 4)
WEEK = dt.date(2026, 11, 30)
DAY = dt.date(2026, 12, 2)
ACT_ID = 21000000001
ACT_FACTS = {"day": DAY, "sport": "swim", "band": "easy", "moving_s": 1800}
T0 = dt.datetime(2026, 12, 1, 7, 30, tzinfo=dt.timezone.utc)
# The columns of the day feedback table, as migration 005 (1.2.5) creates it.
DAY_DDL = (
    "CREATE TABLE IF NOT EXISTS history.day_feedback (account_fp text NOT NULL, day date NOT NULL, rpe smallint, "
    "pain smallint, pain_location text, sharp boolean NOT NULL DEFAULT false, created_at timestamptz NOT NULL "
    "DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (account_fp, day))"
)


def h(text):
    return hashlib.sha256(text.encode()).hexdigest()


def body(name):
    return {"weeks": [], "plan": name, "numbers": [1, 2.5, None]}


def change(cid, kind="easy_today"):
    return {
        "change_id": cid,
        "kind": kind,
        "from_value": {"km": 10},
        "to_value": {"km": 8, "edits": [{"key": "20261207-run"}]},
        "reason": "Pain was 3 of 10 after the long run.",
        "evidence": {"pain": 3},
    }


def fill(store):
    """A season on any store, through its public methods: an active plan with a proposed second version, two
    sessions (one written to Garmin, one tracked in the app), feedback, changes, a cancelled plan and a token."""
    fp = store.account_fp(PROFILE)
    store.install_tag()
    a, _, _ = store.save_preview(fp, None, RACE, 7, {"race_date": RACE.isoformat()}, body("a"), h("a"))
    store.move_plan(a, "active")
    store.save_preview(fp, a, RACE, 7, {"race_date": RACE.isoformat()}, body("b"), h("b"), adopt=False)
    store.put_workout(
        a,
        {
            "workout_key": "20261207-run",
            "version": 1,
            "date_local": dt.date(2026, 12, 7),
            "role": "long",
            "dto_hash": h("w1"),
            "state": "scheduled",
            "garmin_workout_id": 9_000_000_001,
            "garmin_schedule_id": 9_000_000_002,
        },
    )
    store.save_links(
        a,
        1,
        [
            {
                "workout_key": "20261207-run",
                "date_local": dt.date(2026, 12, 7),
                "role": "long",
                "dto_hash": h("w1"),
                "linked_activity_id": 777_000_001,
                "link_status": "done_late",
            },
            {
                "workout_key": "20261209-bike",
                "date_local": dt.date(2026, 12, 9),
                "role": "easy",
                "dto_hash": h("w2"),
                "linked_activity_id": None,
                "link_status": "missed",
            },
        ],
    )
    store.save_feedback(a, "20261207-run", rpe=7, pain=3, pain_location="knee", sharp=False)
    store.save_feedback(a, "20261209-bike", rpe=4)
    store.save_changes(a, WEEK, [change("c" + "1" * 16), change("c" + "2" * 16, "long_run_km")])
    store.set_change_status(a, ["c" + "1" * 16], "approved")
    b, _, _ = store.save_preview(fp, None, OTHER_RACE, 6, {"race_date": OTHER_RACE.isoformat()}, body("c"), h("c"))
    store.move_plan(b, "cancelled")
    token, _ = store.issue_token(a, 1, "commit", {"ops": [{"op": "create", "key": "20261207-run"}]})
    return fp, a, b, token


def memory_store():
    """A MemoryPlanStore on a clock that moves one second a call, from T0."""
    clock = iter(T0 + dt.timedelta(seconds=n) for n in range(10_000))
    return ps.MemoryPlanStore(clock=lambda: next(clock))


def without_time(doc):
    out = dict(doc)
    out.pop("exported_at")
    return out


class Contract:
    """Every store passes these. fresh() empties the store's database and returns a store on it."""

    def fresh(self):
        raise NotImplementedError

    def set_meta(self, store, key, value):
        raise NotImplementedError

    def day_table(self, store, on):
        raise NotImplementedError

    def put_day(self, store, fp, day, rpe, pain, location):
        raise NotImplementedError

    def plan_count(self, store):
        return len(pe.export_data(store)["plans"])

    def season(self):
        store = self.fresh()
        self.day_table(store, False)
        fp, a, b, token = fill(store)
        return store, fp, a, b, token

    def test_round_trip_gives_the_same_file(self):
        store, fp, a, _b, _t = self.season()
        doc = pe.export_data(store)
        self.assertEqual(len(doc["plans"]), 2)
        self.assertEqual(len(doc["plan_versions"]), 3)
        self.assertEqual(len(doc["plan_workouts"]), 2)
        self.assertEqual(len(doc["plan_feedback"]), 2)
        self.assertEqual([c["status"] for c in doc["plan_changes"]], ["approved", "proposed"])
        self.assertEqual(doc["server_version"], version.VERSION)
        self.assertNotIn(pe.DAY_TABLE, doc)
        target = self.fresh()
        self.day_table(target, False)
        counts = pe.import_data(target, json.loads(json.dumps(doc)))
        self.assertEqual(counts["plans"], (2, 2))
        self.assertEqual(counts["plan_versions"], (3, 3))
        self.assertEqual(without_time(pe.export_data(target)), without_time(doc))

    def test_the_imported_plans_work(self):
        store, fp, a, b, _t = self.season()
        doc = pe.export_data(store)
        target = self.fresh()
        pe.import_data(target, doc)
        self.assertEqual(target.account_fp(PROFILE), fp, "the salt came along, so the fingerprint matches")
        plan = target.tracked_plan(fp)
        self.assertEqual((plan["plan_id"], plan["current_version"], plan["latest_version"]), (a, 1, 2))
        self.assertEqual(plan["version_row"]["body"], body("a"))
        self.assertEqual(target.get_plan(fp, b)["status"], "cancelled")
        self.assertEqual([f["pain_location"] for f in target.feedback(a)], ["knee", "none"])
        self.assertEqual(target.links(a)[0]["link_status"], "done_late")
        self.assertEqual(len(target.changes_of(a, week_start=WEEK)), 2)
        self.assertEqual(target.install_tag(), doc["meta"][ps.META_INSTALL_TAG])

    def test_a_second_import_adds_nothing_and_keeps_newer_rows(self):
        store, _fp, a, _b, _t = self.season()
        doc = pe.export_data(store)
        target = self.fresh()
        pe.import_data(target, doc)
        target.save_feedback(a, "20261207-run", pain=5)  # newer than the file
        counts = pe.import_data(target, doc)
        self.assertEqual({t: n[0] for t, n in counts.items()}, dict.fromkeys(counts, 0))
        self.assertEqual(target.feedback(a)[0]["pain"], 5)

    def test_the_file_has_no_token(self):
        store, _fp, _a, _b, token = self.season()
        text = json.dumps(pe.export_data(store))
        self.assertNotIn("plan_tokens", text)
        self.assertNotIn(ps.token_hash(token), text)
        self.assertNotIn(token, text)

    def test_another_salt_is_refused_and_nothing_changes(self):
        store, *_ = self.season()
        doc = pe.export_data(store)
        target = self.fresh()
        own = target.account_fp("9999")  # this database already made its own salt
        with self.assertRaises(pe.ImportRefused) as cm:
            pe.import_data(target, doc)
        self.assertIn("--rebind-account", str(cm.exception))
        self.assertEqual(self.plan_count(target), 0)
        self.assertEqual(target.account_fp("9999"), own)

    def test_rebind_moves_the_rows_to_the_databases_account(self):
        store, fp, a, _b, _t = self.season()
        doc = pe.export_data(store)
        target = self.fresh()
        own = target.account_fp(PROFILE)
        with self.assertRaises(pe.ImportRefused) as cm:
            pe.import_data(target, doc, rebind=True)
        self.assertIn("history worker has indexed a day", str(cm.exception))
        self.set_meta(target, ps.META_ACCOUNT, own)
        pe.import_data(target, doc, rebind=True)
        self.assertNotEqual(own, fp)
        self.assertEqual(target.tracked_plan(own)["plan_id"], a)
        self.assertIsNone(target.tracked_plan(fp))
        self.assertEqual(target.account_fp(PROFILE), own, "the database keeps its own salt")

    def two_accounts(self, own_account, mismatch=False):
        """An export of a database that served two Garmin accounts (PROFILE's season, then OTHER's active plan
        and day feedback of both); `own_account` sets the database's meta account_fp to PROFILE's, `mismatch`
        its account_mismatch (the server signed in to OTHER after the history index took PROFILE)."""
        store, fp, a, b, _t = self.season()
        self.day_table(store, True)
        other = store.account_fp(OTHER)
        c, _, _ = store.save_preview(other, None, RACE, 7, {"race_date": RACE.isoformat()}, body("o"), h("o"))
        store.move_plan(c, "active")
        self.put_day(store, fp, DAY, 5, 4, "achilles")
        self.put_day(store, other, DAY, 2, 0, "none")
        if own_account:
            self.set_meta(store, ps.META_ACCOUNT, fp)
        if mismatch:
            self.set_meta(store, ps.META_MISMATCH, "yes")
        return pe.export_data(store), fp, a, b

    def test_rebind_of_a_file_of_several_accounts_moves_its_own_account_only(self):
        doc, fp, a, b = self.two_accounts(own_account=True)
        self.assertEqual(doc["meta"][ps.META_ACCOUNT], fp)
        target = self.fresh()
        self.day_table(target, True)
        own = target.account_fp(PROFILE)
        self.set_meta(target, ps.META_ACCOUNT, own)
        with self.assertRaises(pe.ImportRefused) as cm:
            pe.import_data(target, doc)
        self.assertIn("--rebind-account", str(cm.exception))
        counts = pe.import_data(target, doc, rebind=True)
        self.assertEqual(counts["plans"], (2, 3), "the other account's plan is left out")
        self.assertEqual(counts[pe.DAY_TABLE], (1, 2))
        self.assertEqual(target.tracked_plan(own)["plan_id"], a)
        out = pe.export_data(target)
        self.assertEqual(sorted(p["plan_id"] for p in out["plans"]), sorted([a, b]))
        self.assertEqual({p["account_fp"] for p in out["plans"]}, {own})
        self.assertEqual([(d["account_fp"], d["pain"]) for d in out[pe.DAY_TABLE]], [(own, 4)])

    def test_rebind_of_several_accounts_needs_the_files_own_account(self):
        doc, *_ = self.two_accounts(own_account=False)
        self.assertIsNone(doc["meta"][ps.META_ACCOUNT])
        target = self.fresh()
        self.day_table(target, True)
        self.set_meta(target, ps.META_ACCOUNT, target.account_fp(PROFILE))
        with self.assertRaises(pe.ImportRefused) as cm:
            pe.import_data(target, doc, rebind=True)
        self.assertIn("several Garmin accounts", str(cm.exception))
        self.assertIn("without --rebind-account into a new database", str(cm.exception))
        self.assertEqual(self.plan_count(target), 0)
        fresh = self.fresh()  # the way out: a database with no salt yet keeps every account
        self.day_table(fresh, True)
        self.assertEqual(pe.import_data(fresh, doc)["plans"], (3, 3))

    def test_a_database_signed_in_to_another_account_exports_no_account(self):
        # account_fp stays PROFILE's while the server uses OTHER: rebinding PROFILE's rows to the new
        # database's account (OTHER's) would move the wrong plans and drop OTHER's own.
        doc, *_ = self.two_accounts(own_account=True, mismatch=True)
        self.assertIsNone(doc["meta"][ps.META_ACCOUNT])
        self.assertNotIn(ps.META_MISMATCH, doc["meta"])
        target = self.fresh()
        self.day_table(target, True)
        self.set_meta(target, ps.META_ACCOUNT, target.account_fp(OTHER))
        with self.assertRaises(pe.ImportRefused) as cm:
            pe.import_data(target, doc, rebind=True)
        self.assertIn("several Garmin accounts", str(cm.exception))
        self.assertEqual(self.plan_count(target), 0)

    def test_a_file_of_several_accounts_imports_again_into_its_own_database(self):
        doc, fp, *_ = self.two_accounts(own_account=True)
        target = self.fresh()
        self.day_table(target, True)
        pe.import_data(target, doc)
        self.set_meta(target, ps.META_ACCOUNT, fp)  # the worker indexes a day of PROFILE's account
        counts = pe.import_data(target, doc)
        self.assertEqual({t: n[0] for t, n in counts.items()}, dict.fromkeys(counts, 0))

    def test_a_file_of_another_account_is_refused(self):
        store, *_ = self.season()
        doc = pe.export_data(store)
        target = self.fresh()
        pe.import_data(
            target,
            {**doc, "plans": [], "plan_versions": [], "plan_workouts": [], "plan_feedback": [], "plan_changes": []},
        )  # the salt only
        self.set_meta(target, ps.META_ACCOUNT, target.account_fp("other profile"))
        with self.assertRaises(pe.ImportRefused) as cm:
            pe.import_data(target, doc)
        self.assertIn("another Garmin account", str(cm.exception))
        self.assertEqual(self.plan_count(target), 0)

    def test_a_second_active_plan_is_refused(self):
        store, fp, *_ = self.season()
        doc = pe.export_data(store)
        target = self.fresh()
        pe.import_data(
            target,
            {**doc, "plans": [], "plan_versions": [], "plan_workouts": [], "plan_feedback": [], "plan_changes": []},
        )
        other, _, _ = target.save_preview(fp, None, RACE, 7, {"race_date": RACE.isoformat()}, body("z"), h("z"))
        target.move_plan(other, "active")
        with self.assertRaises(pe.ImportRefused) as cm:
            pe.import_data(target, doc)
        self.assertIn("another active plan", str(cm.exception))
        self.assertEqual(self.plan_count(target), 1)

    def test_a_bad_value_changes_nothing_and_is_not_shown(self):
        store, *_ = self.season()
        doc = pe.export_data(store)
        bad = copy.deepcopy(doc)
        bad["plan_feedback"][1]["pain_location"] = "not-a-place-4c1d"
        target = self.fresh()
        with self.assertRaises(pe.ImportRefused) as cm:
            pe.import_data(target, bad)
        self.assertEqual(str(cm.exception), "plans file: plan_feedback row 2: pain_location is not valid")
        self.assertEqual(self.plan_count(target), 0)
        self.assertIsNone(pe.export_data(target)["meta"][ps.META_SALT])

    def test_day_feedback_is_exported_and_imported_when_the_table_exists(self):
        store, fp, *_ = self.season()
        self.day_table(store, True)
        self.put_day(store, fp, DAY, 5, 4, "achilles")
        self.put_day(store, fp, DAY + dt.timedelta(days=1), 3, 0, "none")
        doc = pe.export_data(store)
        self.assertEqual([d["day"] for d in doc[pe.DAY_TABLE]], ["2026-12-02", "2026-12-03"])
        self.assertEqual(doc[pe.DAY_TABLE][0]["pain_location"], "achilles")
        target = self.fresh()
        self.day_table(target, True)
        self.assertEqual(pe.import_data(target, doc)[pe.DAY_TABLE], (2, 2))
        self.assertEqual(without_time(pe.export_data(target)), without_time(doc))
        self.assertEqual(pe.import_data(target, doc)[pe.DAY_TABLE], (0, 2))

    def test_day_feedback_into_a_database_without_the_table_is_refused(self):
        store, fp, *_ = self.season()
        self.day_table(store, True)
        self.put_day(store, fp, DAY, 5, 4, "achilles")
        doc = pe.export_data(store)
        target = self.fresh()
        self.day_table(target, False)
        with self.assertRaises(pe.ImportRefused) as cm:
            pe.import_data(target, doc)
        self.assertEqual(str(cm.exception), pe.NO_DAY_TABLE)
        self.assertEqual(self.plan_count(target), 0)
        empty = {**doc, pe.DAY_TABLE: []}
        self.assertEqual(pe.import_data(target, empty)[pe.DAY_TABLE], (0, 0), "no rows: nothing to refuse")

    def test_activity_feedback_is_exported_and_imported_when_the_table_exists(self):
        store, fp, *_ = self.season()
        self.activity_table(store, True)
        over = [{"length": 4, "class": "kick"}, {"length": 9, "class": "fins"}]
        store.save_activity_feedback(
            fp, ACT_ID, ACT_FACTS, rpe=6, equipment=["fins", "pull_buoy"], lengths_override=over
        )
        store.save_activity_feedback(fp, ACT_ID + 1, {**ACT_FACTS, "sport": "run", "band": None}, rpe=8)
        doc = pe.export_data(store)
        rows = doc[pe.ACTIVITY_TABLE]
        self.assertEqual([r["activity_id"] for r in rows], [ACT_ID, ACT_ID + 1])
        self.assertEqual((rows[0]["equipment"], rows[0]["lengths_override"]), (["fins", "pull_buoy"], over))
        self.assertEqual(
            (rows[0]["day"], rows[0]["sport"], rows[0]["band"], rows[0]["moving_s"]),
            ("2026-12-02", "swim", "easy", 1800),
        )
        self.assertEqual((rows[1]["rpe"], rows[1]["band"]), (8, None))
        self.assertIsNone(rows[1]["equipment"])  # never given stays apart from [] (no equipment used)
        target = self.fresh()
        self.day_table(target, False)
        self.activity_table(target, True)
        doc = json.loads(json.dumps(doc))
        self.assertEqual(pe.import_data(target, doc)[pe.ACTIVITY_TABLE], (2, 2))
        self.assertEqual(without_time(pe.export_data(target)), without_time(doc))
        self.assertEqual(pe.import_data(target, doc)[pe.ACTIVITY_TABLE], (0, 2))
        self.assertEqual(target.activity_feedback(fp, ACT_ID)["lengths_override"], over)
        self.assertIsNone(target.activity_feedback(fp, ACT_ID + 1)["equipment"])

    def test_activity_feedback_into_a_database_without_the_table_is_refused(self):
        store, fp, *_ = self.season()
        self.activity_table(store, True)
        store.save_activity_feedback(fp, ACT_ID, ACT_FACTS, rpe=6)
        doc = pe.export_data(store)
        target = self.fresh()
        self.activity_table(target, False)
        with self.assertRaises(pe.ImportRefused) as cm:
            pe.import_data(target, doc)
        self.assertEqual(str(cm.exception), pe.NO_ACTIVITY_TABLE)
        self.assertEqual(self.plan_count(target), 0)
        self.assertNotIn(pe.ACTIVITY_TABLE, pe.export_data(target))


class MemoryStore(Contract, unittest.TestCase):
    def fresh(self):
        return memory_store()

    def set_meta(self, store, key, value):
        store.meta[key] = value

    def day_table(self, store, on):
        if on and not isinstance(getattr(store, "day_feedback_rows", None), dict):
            store.day_feedback_rows = {}
        elif not on and hasattr(store, "day_feedback_rows"):
            del store.day_feedback_rows

    def activity_table(self, store, on):
        if on and not isinstance(getattr(store, "activity_feedback_rows", None), dict):
            store.activity_feedback_rows = {}
        elif not on and hasattr(store, "activity_feedback_rows"):
            del store.activity_feedback_rows

    def put_day(self, store, fp, day, rpe, pain, location):
        store.day_feedback_rows[(fp, day)] = {
            "day": day,
            "rpe": rpe,
            "pain": pain,
            "pain_location": location,
            "sharp": False,
            "created_at": T0,
            "updated_at": T0,
        }

    def test_memory_into_postgres_shape_is_plain_json(self):
        store, *_ = self.season()
        doc = pe.export_data(store)
        self.assertEqual(json.loads(json.dumps(doc, allow_nan=False)), doc)
        self.assertEqual(doc["plans"][0]["created_at"][-6:], "+00:00")


@unittest.skipUnless(DB_URL and HAVE_PSYCOPG, PG_SKIP)
class PostgresStore(Contract, unittest.TestCase):
    def fresh(self):
        history = hs.PgHistoryStore(DB_URL)
        history.forget_all()
        history.migrate()
        self.addCleanup(history.forget_all)
        self.history = history
        return ps.PgPlanStore(DB_URL)

    def set_meta(self, store, key, value):
        self.history.meta_set(key, value)

    def day_table(self, store, on):
        with store.transaction() as c:
            store._rows(c, DAY_DDL if on else f"DROP TABLE IF EXISTS history.{pe.DAY_TABLE}")

    def activity_table(self, store, on):
        if not on:
            with store.transaction() as c:
                store._rows(c, f"DROP TABLE IF EXISTS history.{pe.ACTIVITY_TABLE}")

    def put_day(self, store, fp, day, rpe, pain, location):
        with store.transaction() as c:
            store._rows(
                c,
                "INSERT INTO history.day_feedback (account_fp, day, rpe, pain, pain_location, sharp) "
                "VALUES (%s, %s, %s, %s, %s, false)",
                (fp, day, rpe, pain, location),
            )

    def test_the_file_has_every_column_of_each_table(self):
        store = self.fresh()
        self.day_table(store, True)
        with store.transaction() as c:
            for table, cols in pe.COLUMNS.items():
                got = store._rows(
                    c,
                    "SELECT column_name FROM information_schema.columns WHERE table_schema = 'history' "
                    "AND table_name = %s ORDER BY ordinal_position",
                    (table,),
                )
                self.assertEqual(tuple(r[0] for r in got), cols, table)

    def test_memory_file_into_postgres_and_back(self):
        memory = memory_store()
        if hasattr(memory, "day_feedback_rows"):
            del memory.day_feedback_rows
        fill(memory)
        doc = pe.export_data(memory)
        target = self.fresh()
        self.day_table(target, False)
        pe.import_data(target, doc)
        doc[pe.CHECKIN_TABLE] = []  # Postgres has the check-ins' table (migration 006), the memory store does not
        self.assertEqual(without_time(pe.export_data(target)), without_time(doc))


class Schema(unittest.TestCase):
    """The file's tables and columns are the migrations' (003, and 005 once it exists), but the tokens."""

    def tables_in_sql(self):
        found = {}
        for _v, _n, path in hs.migration_files():
            with open(path, encoding="utf-8") as fh:
                sql = fh.read()
            for name, cols in re.findall(r"CREATE TABLE IF NOT EXISTS history\.(\w+) \((.*?)\n\);", sql, re.S):
                lines = [ln.split("--")[0].strip() for ln in cols.splitlines()]
                found[name] = tuple(ln.split()[0] for ln in lines if ln and not ln.startswith("PRIMARY KEY"))
        return found

    def test_every_plan_table_but_the_tokens_is_in_the_file_with_every_column(self):
        sql = self.tables_in_sql()
        plan_tables = {t for t in sql if t.startswith("plan") or t in pe.ACCOUNT_TABLES} - {"plan_tokens"}
        self.assertEqual(plan_tables - set(pe.COLUMNS), set(), "a plan table the export leaves out")
        for table in plan_tables:
            self.assertEqual(sql[table], pe.COLUMNS[table], table)
        self.assertNotIn("plan_tokens", pe.COLUMNS)


class FileChecks(unittest.TestCase):
    def setUp(self):
        store = memory_store()
        if hasattr(store, "day_feedback_rows"):
            del store.day_feedback_rows
        fill(store)
        self.doc = pe.export_data(store)

    def refused(self, doc, text):
        with self.assertRaises(pe.ImportRefused) as cm:
            pe.check_document(doc)
        self.assertIn(text, str(cm.exception))
        return str(cm.exception)

    def test_activity_feedback_rows(self):
        fp = self.doc["plans"][0]["account_fp"]
        row = {
            "account_fp": fp,
            "activity_id": ACT_ID,
            "day": "2026-12-02",
            "sport": "swim",
            "band": "easy",
            "moving_s": 1800,
            "rpe": 6,
            "equipment": ["fins"],
            "lengths_override": [{"length": 4, "class": "kick"}],
            "created_at": "2026-12-02T07:00:00+00:00",
            "updated_at": "2026-12-02T07:00:00+00:00",
        }
        pe.check_document({**self.doc, pe.ACTIVITY_TABLE: [row]})
        for equipment in (None, []):  # null: never given; []: no equipment used
            tables, _meta = pe.check_document({**self.doc, pe.ACTIVITY_TABLE: [{**row, "equipment": equipment}]})
            self.assertEqual(tables[pe.ACTIVITY_TABLE][0]["equipment"], equipment)
        for col, bad in (
            ("equipment", ["pull_buoy", "fins"]),  # not in the fixed order
            ("equipment", ["flippers"]),
            ("lengths_override", [{"length": 4, "class": "kick", "note": "x"}]),
            ("sport", "rowing"),
            ("rpe", 11),
            ("activity_id", 0),
        ):
            with self.subTest(col=col, bad=bad):
                self.refused(
                    {**self.doc, pe.ACTIVITY_TABLE: [{**row, col: bad}]}, f"activity_feedback row 1: {col} is not valid"
                )
        self.refused({**self.doc, pe.ACTIVITY_TABLE: [row, row]}, "activity_feedback row 2 repeats the key")

    def test_the_document_itself(self):
        self.refused([], "not an export of this server")
        self.refused({**self.doc, "format": "other"}, "not an export of this server")
        self.refused({**self.doc, "format_version": 2}, "format version is not 1")
        self.refused({k: v for k, v in self.doc.items() if k != "plan_changes"}, "plan_changes is missing")
        self.refused({**self.doc, "plans": {}}, "plans is not a list")
        self.refused({**self.doc, "meta": {ps.META_SALT: "zz", ps.META_INSTALL_TAG: None}}, "meta fp_salt")
        self.refused({**self.doc, "meta": {ps.META_SALT: None, ps.META_INSTALL_TAG: None}}, "meta fp_salt")

    def test_rows(self):
        doc = copy.deepcopy(self.doc)
        doc["plans"][0]["extra"] = 1
        self.refused(doc, "plans row 1 does not have the columns of plans")
        for table, col, value in (
            ("plans", "race_date", "2027-02-30"),
            ("plans", "created_at", "2026-12-01T07:30:00"),  # no time zone
            ("plans", "status", "paused"),
            ("plan_versions", "body", ["not", "an", "object"]),
            ("plan_versions", "rules_version", True),
            ("plan_workouts", "workout_key", "w03-long"),
            ("plan_workouts", "garmin_workout_id", 0),
            ("plan_workouts", "garmin_workout_id", 2**63),  # Postgres bigint holds at most 2**63 - 1
            ("plan_workouts", "garmin_schedule_id", 2**63),
            ("plan_workouts", "linked_activity_id", 2**63),
            ("plan_feedback", "rpe", 11),
            ("plan_changes", "reason", "line\nbreak"),
            ("plan_changes", "kind", "rewrite_everything"),
        ):
            doc = copy.deepcopy(self.doc)
            doc[table][0][col] = value
            text = self.refused(doc, f"{table} row 1: {col} is not valid")
            self.assertNotIn(str(value), text.replace(table, "").replace(col, ""))

    def test_the_largest_garmin_id_is_bigints(self):
        doc = copy.deepcopy(self.doc)
        for col in ("garmin_workout_id", "garmin_schedule_id", "linked_activity_id"):
            doc["plan_workouts"][0][col] = 2**63 - 1
        self.assertEqual(pe.check_document(doc)[0]["plan_workouts"][0]["garmin_workout_id"], 2**63 - 1)
        store = memory_store()
        plan, _, _ = store.save_preview(store.account_fp(PROFILE), None, RACE, 7, {}, body("a"), h("a"))
        row = {"workout_key": "20261207-run", "version": 1, "date_local": dt.date(2026, 12, 7), "role": "long"}
        with self.assertRaises(ValueError):
            store.put_workout(plan, {**row, "dto_hash": h("w"), "state": "scheduled", "garmin_workout_id": 2**63})

    def test_the_meta_account(self):
        self.refused({**self.doc, "meta": {**self.doc["meta"], ps.META_ACCOUNT: "x" * 64}}, "meta account_fp")

    def test_keys_and_links_between_tables(self):
        doc = copy.deepcopy(self.doc)
        doc["plan_versions"].append(dict(doc["plan_versions"][0]))
        self.refused(doc, "plan_versions row 4 repeats the key of an earlier row")
        doc = copy.deepcopy(self.doc)
        doc["plan_feedback"][0]["plan_id"] = "f" * 32
        self.refused(doc, "a row of plan_feedback belongs to no plan in the file")
        doc = copy.deepcopy(self.doc)
        for plan in doc["plans"]:
            plan["status"] = "active"
        self.refused(doc, "two active plans of one account")

    def test_the_checks_hold_plan_stores_lists(self):
        self.assertEqual(set(pe.CHECKS), set(pe.COLUMNS))
        for table, cols in pe.COLUMNS.items():
            self.assertEqual(tuple(pe.CHECKS[table]), cols, table)
            self.assertEqual(set(pe.KEYS[table]) - set(cols), set(), table)


class Cli(unittest.TestCase):
    def setUp(self):
        self.store = memory_store()
        fill(self.store)
        self.target = ps.MemoryPlanStore()
        self.migrated = []
        self.dir = tempfile.mkdtemp(prefix="plan-export-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def run_cli(self, args, store=None, environ=None, stdin=None):
        out, stdout = io.StringIO(), io.StringIO()
        rc = pe.cli(
            {"DATABASE_URL": "postgresql://u:pw@h/db"} if environ is None else environ,
            args,
            build_store=lambda dsn: store if store is not None else self.store,
            migrate=self.migrated.append,
            out=out,
            stdout=stdout,
            stdin=stdin,
        )
        return rc, out.getvalue(), stdout.getvalue()

    def test_export_to_a_file_and_import_it(self):
        path = os.path.join(self.dir, "plans.json")
        rc, out, stdout = self.run_cli(["--export-plans", path])
        self.assertEqual((rc, stdout), (0, ""))
        self.assertTrue(out.startswith("plans export: wrote plans 2, plan_versions 3, plan_workouts 2,"), out)
        if os.name == "posix":
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["format"], pe.FORMAT)
        rc, out, _ = self.run_cli(["--import-plans", path], store=self.target)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.migrated, ["postgresql://u:pw@h/db"])
        self.assertTrue(out.startswith("plans import: added plans 2 of 2, plan_versions 3 of 3,"), out)
        rc, out, _ = self.run_cli(["--import-plans", path], store=self.target)
        self.assertIn("plans 0 of 2", out)

    def test_export_to_stdout_is_one_json_line(self):
        rc, out, stdout = self.run_cli(["--export-plans", "-"])
        self.assertEqual(rc, 0)
        self.assertEqual(stdout.count("\n"), 1)
        self.assertTrue(stdout.isascii())
        self.assertEqual(json.loads(stdout)["format"], pe.FORMAT)
        self.assertNotIn("{", out)
        rc, out, _ = self.run_cli(
            ["--import-plans", "-", "--rebind-account"], store=self.target, stdin=io.StringIO(stdout)
        )
        self.assertEqual(rc, 1)
        self.assertIn("--rebind-account needs the account", out)
        noisy = "plans export: wrote plans 2\r\n" + stdout.replace("\n", "\r\n")  # as a terminal passes it
        rc, out, _ = self.run_cli(["--import-plans", "-"], store=self.target, stdin=io.StringIO(noisy))
        self.assertEqual(rc, 0, out)
        two = stdout + stdout
        self.assertEqual(self.run_cli(["--import-plans", "-"], stdin=io.StringIO(two))[1], "plans file: not JSON\n")

    def test_a_bad_file_runs_no_migration(self):
        doc = pe.export_data(self.store)
        doc["plan_feedback"][0]["pain"] = 11
        path = os.path.join(self.dir, "bad-value.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        rc, out, _ = self.run_cli(["--import-plans", path], store=self.target)
        self.assertEqual((rc, out), (1, "plans file: plan_feedback row 1: pain is not valid\n"))
        self.assertEqual(self.migrated, [], "a file that fails a check changes nothing, not even the schema")

    def test_usage_and_settings(self):
        for args in (
            [],
            ["--export-plans"],
            ["--export-plans", "f", "--rebind-account"],
            ["--import-plans", "f", "x"],
            ["--plans", "f"],
        ):
            self.assertEqual(self.run_cli(args)[0], 2, args)
        rc, out, _ = self.run_cli(["--export-plans", "-"], environ={})
        self.assertEqual(
            (rc, out.strip()),
            (1, "plans export: DATABASE_URL is not set (the plans live in history search's database)"),
        )

    def test_failures_are_one_line_without_values(self):
        def broken(dsn):
            raise ConnectionError(f"could not connect to {dsn}")

        out = io.StringIO()
        rc = pe.cli({"DATABASE_URL": "postgresql://u:pw@h/db"}, ["--export-plans", "-"], build_store=broken, out=out)
        self.assertEqual((rc, out.getvalue()), (1, "plans export: failed (ConnectionError)\n"))
        path = os.path.join(self.dir, "bad.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        self.assertEqual(self.run_cli(["--import-plans", path])[1], "plans file: not JSON\n")
        rc, out, _ = self.run_cli(["--import-plans", os.path.join(self.dir, "missing.json")])
        self.assertEqual((rc, out), (1, "plans import: cannot use the file (FileNotFoundError)\n"))
        self.store.is_ready = False
        rc, out, _ = self.run_cli(["--export-plans", "-"])
        self.assertEqual((rc, out), (1, "plans export: the plan tables do not exist; nothing to export\n"))

    def test_launch_runs_it(self):
        env = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
        p = subprocess.run(
            [sys.executable, "-B", os.path.join(EXT, "launch.py"), "--export-plans", "-"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertEqual(p.stdout, "")
        self.assertIn("plans export: DATABASE_URL is not set", p.stderr)


if __name__ == "__main__":
    unittest.main()
