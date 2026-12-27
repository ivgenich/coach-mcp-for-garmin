"""The upgrade of a Postgres that holds data: a database as release 1.4.4 left it (fixtures/upgrade/: its schema and
made-up rows in every table), then this build's start-up migrations. Nothing may be lost, this build must read every
row, a second start must change nothing, and the tables must end up the same as in a new install.

The database tests need COACH_TEST_DATABASE_URL and a role that may create databases (CI's "tests (postgres)" job):
each run makes its own two databases on that server and drops them. The others run everywhere.

    cd ext && python3 -m unittest discover -s tests -t tests -p test_upgrade_1_4_4_pg.py
"""

from __future__ import annotations

import collections
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import secrets
import unittest
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import analysis_store
import checkin_store
import enqueue
import garmin_guard_pg
import history_retrieval as hr
import history_store as hs
import jobqueue
import plan_store
import worker_garmin
import workout_copies

DB_URL = os.environ.get("COACH_TEST_DATABASE_URL", "").strip()
HAVE_PSYCOPG = importlib.util.find_spec("psycopg") is not None
PG_SKIP = "needs psycopg and COACH_TEST_DATABASE_URL (Postgres with pgvector)"
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "upgrade")
PROFILE = "900001"  # the made-up Garmin profile id whose fingerprint 1.4.4 stored
FP = "484ce945d0983576622f3012a0b975c2abe6ff88c07ca97795a9ab9a3a9adade"
TOKEN_KEY = hashlib.sha256(b"upgrade fixture token key").digest()
ACTIVE, DRAFT = "1" * 32, "2" * 32
FOREVER = 4102444800.0  # the login cooldown's end in the fixture (2100)


def fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as fh:
        return fh.read()


def statements(sql):
    return [line.rstrip() for line in sql.splitlines() if line.strip() and not line.lstrip().startswith("--")]


def lost(before, after):
    """What `before` ({table: rows as dicts}) has and `after` has not. A new column or a new row is no loss."""
    out = []
    for table, rows in before.items():
        columns = set(rows[0]) if rows else set()
        have = collections.Counter(
            json.dumps({k: v for k, v in row.items() if k in columns}, sort_keys=True) for row in after.get(table, [])
        )
        want = collections.Counter(json.dumps(row, sort_keys=True) for row in rows)
        out += [(table, row) for row in (want - have).elements()]
        if table not in after:
            out.append((table, "the table"))
    return out


class Fixture(unittest.TestCase):
    def test_a_released_migration_file_never_changes(self):
        """A database that recorded a version never runs that file again: an edit reaches new installs only."""
        text = fixture("schema_1_4_4.sql")
        sections = re.split(r"^-- (?:file|from): (\S+)$", text, flags=re.M)
        frozen = dict(zip(sections[1::2], sections[2::2]))
        files = {name: path for _version, name, path in hs.migration_files()}
        released = [name for name in frozen if name.endswith(".sql")]
        self.assertEqual(len(released), 8)
        for name in released:
            with self.subTest(name=name), open(files[name], encoding="utf-8") as fh:
                want = statements(frozen[name])
                self.assertIn("INSERT INTO history.schema_migrations", want.pop())
                self.assertEqual(statements(fh.read()), want, "add a new migration file, do not edit a released one")

    def test_every_table_of_the_schema_has_rows(self):
        tables = set(re.findall(r"CREATE TABLE IF NOT EXISTS history\.(\w+)", fixture("schema_1_4_4.sql")))
        filled = set(re.findall(r"^(?:INSERT INTO|UPDATE) history\.(\w+)", fixture("rows_1_4_4.sql"), flags=re.M))
        self.assertEqual(tables - filled, {"schema_migrations"})
        self.assertGreaterEqual(len(tables), 16)

    def test_lost_sees_a_missing_changed_or_doubled_row_and_no_new_column(self):
        before = {"t": [{"a": 1}, {"a": 2}, {"a": 2}]}
        self.assertEqual(
            lost(before, {"t": [{"a": 2, "b": 0}, {"a": 1, "b": 0}, {"a": 2, "b": 0}, {"a": 3, "b": 0}]}), []
        )
        self.assertEqual(lost(before, {"t": [{"a": 1}, {"a": 2}]}), [("t", '{"a": 2}')])
        self.assertEqual(lost(before, {"t": [{"a": 9}, {"a": 2}, {"a": 2}]}), [("t", '{"a": 1}')])
        self.assertEqual(lost({"t": []}, {}), [("t", "the table")])


@unittest.skipUnless(DB_URL and HAVE_PSYCOPG, PG_SKIP)
class Upgrade(unittest.TestCase):
    def database(self):
        """The URL of a new, empty database on the test server, dropped when the test ends."""
        name = f"coach_upgrade_{secrets.token_hex(6)}"
        with jobqueue.connect(DB_URL) as c:
            c.execute(f"CREATE DATABASE {name} TEMPLATE template0")
        self.addCleanup(self.drop, name)
        return urlsplit(DB_URL)._replace(path=f"/{name}").geturl()

    def drop(self, name):
        with jobqueue.connect(DB_URL) as c:
            c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")

    def released(self):
        """A database as 1.4.4 left it."""
        dsn = self.database()
        with jobqueue.connect(dsn) as c:
            c.execute(fixture("schema_1_4_4.sql"))
            c.execute(fixture("rows_1_4_4.sql"))
        return dsn

    def start(self, dsn):
        """Every migration the app and the worker run at their start, in the worker's order; the versions applied."""
        applied = hs.PgHistoryStore(dsn).migrate()
        jobqueue.PgJobQueue(dsn).migrate()
        garmin_guard_pg.PgSharedState(dsn, ZoneInfo("UTC")).migrate()
        worker_garmin.PgTokenStore(dsn, TOKEN_KEY).migrate()
        checkin_store.PgCheckinStore(dsn).migrate()
        analysis_store.PgAnalysisStore(dsn).migrate()
        workout_copies.PgWorkoutCopies(dsn).migrate()
        hr.ensure_doc_table(dsn)
        return applied

    def rows(self, dsn):
        with jobqueue.connect(dsn) as c:
            tables = c.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'history' "
                "AND table_type = 'BASE TABLE' ORDER BY 1"
            ).fetchall()
            return {
                t: [r[0] for r in c.execute(f"SELECT to_jsonb(x) FROM history.{t} AS x").fetchall()] for (t,) in tables
            }

    def shape(self, dsn):
        """Columns, indexes and constraints, without the order the columns were added in."""
        with jobqueue.connect(dsn) as c:
            return {
                "columns": c.execute(
                    "SELECT table_name, column_name, udt_name, is_nullable, column_default, is_generated "
                    "FROM information_schema.columns WHERE table_schema = 'history' ORDER BY 1, 2"
                ).fetchall(),
                "indexes": c.execute(
                    "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'history' ORDER BY 1"
                ).fetchall(),
                "constraints": c.execute(
                    "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE connamespace = 'history'::regnamespace ORDER BY 1, 2"
                ).fetchall(),
            }

    def test_no_row_is_lost_and_a_second_start_changes_nothing(self):
        dsn = self.released()
        before = self.rows(dsn)
        self.assertEqual([t for t, rows in before.items() if not rows], [], "the fixture fills every table")
        self.assertEqual((len(before["days"]), len(before["weeks"]), len(before["jobs"])), (121, 16, 5))
        newer = [v for v, _name, _path in hs.migration_files() if v > 8]
        self.assertEqual(self.start(dsn), newer)
        once = self.rows(dsn)
        self.assertEqual(lost(before, once), [])
        self.assertEqual(
            {t: len(once[t]) for t in before if t != "schema_migrations"},
            {t: len(before[t]) for t in before if t != "schema_migrations"},
        )
        self.assertEqual(self.start(dsn), [])
        again = self.rows(dsn)
        self.assertEqual(lost(once, again) + lost(again, once), [])

    def test_the_start_up_retention_removes_nothing_that_is_still_kept(self):
        dsn = self.released()
        self.start(dsn)
        before = self.rows(dsn)
        self.assertEqual(checkin_store.PgCheckinStore(dsn).retention(only_if_present=True), 0)
        self.assertEqual(analysis_store.PgAnalysisStore(dsn).retention(only_if_present=True), 0)
        self.assertEqual(set(plan_store.PgPlanStore(dsn).retention().values()), {0})
        self.assertEqual(lost(before, self.rows(dsn)), [])

    def test_an_upgraded_database_has_the_same_tables_as_a_new_one(self):
        old, new = self.released(), self.database()
        self.start(old)
        self.start(new)
        want, got = self.shape(new), self.shape(old)
        for part in want:
            self.assertEqual(got[part], want[part], part)

    def test_this_build_reads_the_history_and_the_queue(self):
        dsn = self.released()
        self.start(dsn)
        with jobqueue.connect(dsn) as c:
            today = c.execute("SELECT current_date").fetchone()[0]
        ago = lambda n: today - dt.timedelta(days=n)  # noqa: E731
        store = hs.PgHistoryStore(dsn)
        self.assertEqual(hs.account_check(store, PROFILE), (FP, hs.ACCOUNT_OK))
        days = store.days(FP, ago(400), today)
        self.assertEqual([d["date"] for d in days], [ago(n) for n in range(121, 0, -1)])
        self.assertEqual([d["numbers"]["hrv"] for d in days[1:]], [52 + n % 9 for n in range(120, 0, -1)])
        self.assertEqual(
            (days[0]["empty"], days[-1]["final"], days[-1]["numbers"]["run_meters"]), (True, False, 9012.25)
        )
        weeks = store.weeks(FP, ago(400), today)
        self.assertEqual((len(weeks), weeks[0]["numbers"]["level"], weeks[0]["rules_version"]), (16, "yellow", 4))
        with jobqueue.connect(dsn) as c:
            found = c.execute(
                hr._KEYWORD_SQL,
                {"q": "bike", "fp": FP, "kind": "week", "date_from": "2000-01-01", "date_to": "2999-01-01", "k": 50},
            ).fetchall()
        self.assertEqual(len(found), 16)
        self.assertEqual(worker_garmin.PgTokenStore(dsn, TOKEN_KEY).get(), '{"di_token": "TEST-ONLY-made-up"}')
        guard = garmin_guard_pg.PgSharedState(dsn, ZoneInfo("UTC"))
        self.assertEqual(guard.get_cooldowns(), {"login": FOREVER})
        self.assertEqual(guard.get_outcomes().last_fail_group, "login")

        queue = jobqueue.PgJobQueue(dsn)
        stats = queue.stats()
        self.assertEqual([stats[s] for s in jobqueue.STATUSES], [2, 1, 1, 1])
        self.assertEqual(queue.reap()["requeued"], 1, "the job the old worker held when it was stopped")
        job = queue.claim("w-new", ["index_day"])
        self.assertEqual((job.key, job.attempts), (f"index_day:{ago(1)}", 3))
        self.assertEqual(job.payload, {"date": ago(1).isoformat(), "backfill": True})
        self.assertTrue(queue.heartbeat(job) and queue.complete(job))
        self.assertGreaterEqual(enqueue.run(queue, today, store=store)["added"], 1, "the scheduler's run")

    def test_this_build_reads_and_writes_the_athletes_own_data(self):
        dsn = self.released()
        self.start(dsn)
        checkins, plans, analyses = (
            checkin_store.PgCheckinStore(dsn),
            plan_store.PgPlanStore(dsn),
            analysis_store.PgAnalysisStore(dsn),
        )
        for store in (checkins, plans, analyses):
            self.assertEqual(store.account_fp(PROFILE), FP)
        with jobqueue.connect(dsn) as c:
            today = c.execute("SELECT current_date").fetchone()[0]
        ago = lambda n: today - dt.timedelta(days=n)  # noqa: E731
        kept = checkins.checkins(FP, ago(89), today)
        self.assertEqual([r["day"] for r in kept], [today, ago(1), ago(80)])
        self.assertEqual(
            [(r["feel"], r["legs"], r["symptoms"], r["pain"], r["sharp"]) for r in kept],
            [(4, "normal", "none", 0, False), (None, "heavy", None, None, None), (2, "sore", "nose_throat", 3, True)],
        )
        # A correction merges with the stored record, as it did before the upgrade.
        _old, new = checkins.save(FP, ago(1), {"feel": 3})
        self.assertEqual((new["feel"], new["legs"]), (3, "heavy"))

        plan = plans.get_plan(FP)
        self.assertEqual((plan["plan_id"], plan["status"], plan["current_version"]), (ACTIVE, "active", 2))
        self.assertEqual(plan["version_row"]["body"]["content_hash"], plan["version_row"]["content_hash"])
        sessions = [s["key"] for w in plan["version_row"]["body"]["weeks"] for s in w["sessions"]]
        links = plans.links(ACTIVE)
        self.assertEqual({r["workout_key"] for r in links}, set(sessions[:2]))
        self.assertEqual({(r["state"], r["link_status"]) for r in links}, {("scheduled", "done"), ("local", "missed")})
        feedback = {
            r["workout_key"]: (r["rpe"], r["pain"], r["pain_location"], r["sharp"]) for r in plans.feedback(ACTIVE)
        }
        self.assertEqual(feedback, {sessions[0]: (6, 2, "knee", False), sessions[1]: (None, 4, "calf", True)})
        self.assertEqual([c["status"] for c in plans.changes_of(ACTIVE)], ["approved"])
        self.assertEqual(plans.get_plan(FP, DRAFT)["status"], "draft")
        by_date = plans.day_feedback(FP, ago(392), today)
        self.assertEqual(
            [(r["day"], r["rpe"], r["pain_location"]) for r in by_date], [(ago(300), 3, None), (ago(1), 7, "achilles")]
        )
        self.assertIsNone(plans.activity_feedback(FP, 7001)["equipment"])
        self.assertEqual(plans.activity_feedback(FP, 7002)["equipment"], [])
        swim = plans.activity_feedback(FP, 7003)
        self.assertEqual((swim["equipment"], swim["lengths_override"]), (["paddles"], [{"length": 3, "class": "kick"}]))
        # 1.4.5's red-flag marks need no migration: a database from 1.4.4 has none and takes one.
        self.assertEqual(plans.red_flag_held(FP, today), ())
        plans.mark_red_flag(FP, "d", ago(1), today)
        self.assertEqual(checkins.red_flag_held(FP, today), ("pain",))

        self.assertEqual(analyses.stored(FP, [7001, 7004], "3"), {7001})
        (row,) = analyses.trend_rows(FP, "run", ago(30), today)
        self.assertEqual((row["activity_id"], row["day"]), (7001, ago(10)))
        self.assertEqual(row["metrics"]["values"]["decoupling"], -2.4)


if __name__ == "__main__":
    unittest.main()
