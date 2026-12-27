"""Tests for launch.py, feature_startup.py and the tool modules with LOCAL_DB (1.4.1): the plan tools, plan tracking,
the check-ins and the stored analyses on the local SQLite file without Postgres or a history index; the startup
(the tables, the bound account, the daily upkeep); the --check-config lines; the tool policy (plan_commit never).

    cd ext && python3 -B -m unittest discover -s tests -t tests -p test_launch_local_db.py

The policy test needs upstream garmin_mcp on mcp 2.x; the rest is standard library.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import io
import os
import tempfile
import threading
import unittest
from unittest import mock

import analysis_store as ast
import analysis_tools
import analyze_activity  # the real module and its analyzer, imported before load_launch's stubs
import checkin_store as cs
import checkin_tools
import feature_config
import feature_startup
import garmin_guard
import local_db
import plan_store as ps
import plan_tools

from test_launch_support import FULL, HAVE_UPSTREAM, captured_records, load_launch, Stubs, UpstreamCase

ALL = {"PLAN_TOOLS": "on", "PLAN_TRACKING": "on", "ACTIVITY_FEEDBACK": "on", "CHECKIN": "on", "ANALYSIS_STORE": "on"}
PLAN_TOOLS = frozenset({"plan_assess", "plan_preview", "plan_get"})


class Local(unittest.TestCase):
    """A LOCAL_DB file of its own and fresh app stores for each test."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "coach.db")
        for patcher in (mock.patch.dict(local_db._STORES, clear=True), mock.patch.dict(local_db._DBS, clear=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def env(self, **changes):
        env = {**FULL, "REPORT_TZ": "UTC", "LOCAL_DB": self.path, **ALL, **changes}
        return {k: v for k, v in env.items() if v is not None}

    def cfg(self, **changes):
        return feature_config.load(self.env(**changes))


class Wanted(Local):
    def test_the_switches_need_no_history_search(self):
        cfg = self.cfg()
        self.assertFalse(cfg.history)
        self.assertTrue(feature_startup.plan_tools_wanted(cfg))
        self.assertTrue(feature_startup.checkin_wanted(cfg))
        self.assertTrue(feature_startup.analysis_wanted(cfg))
        self.assertFalse(feature_startup.history_tools_wanted(cfg))
        self.assertEqual(feature_startup.local_db(cfg), self.path)

    def test_hosted_rules_are_unchanged(self):
        off = feature_config.load({**FULL, **ALL})
        for wanted in (
            feature_startup.plan_tools_wanted,
            feature_startup.checkin_wanted,
            feature_startup.analysis_wanted,
        ):
            self.assertFalse(wanted(off))
        self.assertIsNone(feature_startup.local_db(off))


class StoresFromConfig(Local):
    def test_each_tool_module_builds_its_store_on_the_file(self):
        cfg = self.cfg()
        for module, kind in (
            (plan_tools, local_db.SqlitePlanStore),
            (checkin_tools, local_db.SqliteCheckinStore),
            (analysis_tools, local_db.SqliteAnalysisStore),
        ):
            with self.subTest(module=module.__name__), mock.patch.dict(module._STORE, clear=True):
                store = module.store_from_config(cfg)
                self.assertIsInstance(store, kind)
                self.assertIs(module.store_from_config(cfg), store)
        self.assertTrue(os.path.exists(self.path))


class ToolsOnTheFile(Local):
    """The tools as launch.py registers them (no store passed in): plan_get, plan_activate and the check-ins keep
    their data in the file, across a restart (a new store on the same file)."""

    def setUp(self):
        super().setUp()
        import activity_feedback
        import checkin
        import plan_tracking

        for module in (plan_tracking, activity_feedback, checkin):
            self.addCleanup(module.configure, *((None, None) if module is checkin else (None,)))
        for module in (plan_tools, checkin_tools, analysis_tools):
            patcher = mock.patch.dict(module._STORE, clear=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.added = {}

        def adder(fn, name=None, description=None, **kwargs):
            self.added[name] = fn
            return fn

        cfg = self.cfg()
        client = FakeClient([{"userProfileId": 777}] * 4)
        plan_tools.register(adder, cfg, lambda: client, today=lambda: TODAY)
        checkin_tools.register(adder, cfg, lambda: client, today=lambda: TODAY)
        analysis_tools.register(adder, cfg, lambda: client, today=lambda: TODAY)

    def call(self, name, **kwargs):
        import asyncio

        return asyncio.run(self.added[name](**kwargs))

    def test_plans_and_check_ins_are_kept_in_the_file(self):
        self.assertEqual(self.call("plan_get"), plan_tools.TEXT_NO_ACCOUNT_LOCAL)  # no account bound yet
        plans = local_db.store("plan", self.path)
        fp, _ = plans.bind_account("777")
        pid, _, _ = plans.save_preview(fp, None, dt.date(2027, 4, 4), 1, {}, {"weeks": []}, "b" * 64)
        self.assertIn(pid, self.call("plan_get"))
        self.assertIn("active", self.call("plan_activate", plan_id=pid, action="start", version=1))
        self.assertIn('"stored":true', self.call("log_checkin", feel=4).replace(" ", ""))
        restarted = local_db.SqlitePlanStore(local_db.LocalDB(self.path))
        self.assertEqual(restarted.get_plan(fp, pid)["status"], "active")
        (row,) = local_db.SqliteCheckinStore(local_db.LocalDB(self.path)).checkins(fp, TODAY, TODAY)
        self.assertEqual(row["feel"], 4)

    def test_another_account_names_the_local_way_out(self):
        """HISTORY_FORGET=yes would stop a local server at startup: the texts say to delete the file instead."""
        local_db.store("plan", self.path).bind_account("888")  # the file is someone else's; Garmin answers 777
        local_db.store("plan", self.path).bind_account("777")  # flagged
        texts = {
            "plan_get": self.call("plan_get"),
            "log_checkin": self.call("log_checkin", feel=4),
            "get_metric_trend": self.call(
                "get_metric_trend", metric="ef", sport="run", start_date="2026-11-01", end_date="2026-11-30"
            ),
        }
        self.assertEqual(texts["plan_get"], plan_tools.TEXT_NO_ACCOUNT_LOCAL)
        self.assertEqual(texts["log_checkin"], checkin_tools.TEXT_OTHER_ACCOUNT_LOCAL)
        self.assertEqual(texts["get_metric_trend"], analysis_tools.TEXT_OTHER_ACCOUNT_LOCAL)
        for name, text in texts.items():
            with self.subTest(name):
                self.assertTrue(text.startswith("No data: "))
                self.assertIn("docs/local-database.md", text)
                self.assertNotIn("HISTORY_FORGET", text)
                self.assertNotIn("history index", text)


class FakeGuard:
    def __init__(self, blocked=False):
        self.blocked, self.calls = blocked, []

    def before_call(self, caller):
        self.calls.append(("before", caller))
        if self.blocked:
            raise garmin_guard.GuardBlocked("cooldown")

    def live_call_started(self):
        self.calls.append(("started",))

    def live_call_finished(self):
        self.calls.append(("finished",))

    def after_outcome(self, caller, group):
        self.calls.append(("outcome", caller, group))


class FakeClient:
    def __init__(self, answers):
        self.answers, self.days = list(answers), []

    def get_stats(self, day):
        self.days.append(day)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


TODAY = dt.date(2026, 12, 10)


class ProfileId(unittest.TestCase):
    def profile(self, client, guard=None):
        return feature_startup.local_profile_id(guard, get_client=lambda: client, today=lambda: TODAY)

    def test_todays_summary_then_yesterdays(self):
        guard = FakeGuard()
        client = FakeClient([{"userProfileId": None}, {"userProfileId": 4242}])
        self.assertEqual(self.profile(client, guard), "4242")
        self.assertEqual(client.days, ["2026-12-10", "2026-12-09"])
        self.assertEqual(guard.calls.count(("before", garmin_guard.TOOL)), 2)
        self.assertEqual(guard.calls[-1], ("outcome", garmin_guard.TOOL, None))

    def test_no_client_a_cooldown_or_a_failure_is_none(self):
        self.assertIsNone(self.profile(None))
        client = FakeClient([{"userProfileId": 1}])
        self.assertIsNone(self.profile(client, FakeGuard(blocked=True)))
        self.assertEqual(client.days, [])  # the guard refused before Garmin
        guard = FakeGuard()
        self.assertIsNone(self.profile(FakeClient([RuntimeError("Garmin 500")]), guard))
        self.assertEqual(guard.calls[-1][:2], ("outcome", garmin_guard.TOOL))
        self.assertIsNotNone(guard.calls[-1][2])


class Upkeep(Local):
    def test_binds_the_account_finishes_past_plans_and_keeps_the_retention(self):
        cfg = self.cfg()
        plans = local_db.store("plan", self.path)
        fp = plans.account_fp("777")
        pid, _, _ = plans.save_preview(fp, None, dt.date(2020, 1, 5), 1, {}, {"weeks": []}, "a" * 64)
        plans.move_plan(pid, "active")
        self.assertIsNone(plans.history_account())
        with captured_records() as records:
            self.assertTrue(feature_startup.local_upkeep_round(cfg, None, profile=lambda guard: "777"))
        self.assertEqual(plans.history_account(), fp)
        self.assertEqual(plans.get_plan(fp, pid)["status"], "finished")
        self.assertEqual([r.getMessage() for r in records], [])
        # Another Garmin account later: flagged, the plans hidden, nothing overwritten.
        with captured_records() as records:
            self.assertTrue(feature_startup.local_upkeep_round(cfg, None, profile=lambda guard: "888"))
        self.assertIsNone(plans.history_account())
        self.assertNotIn("888", "\n".join(r.getMessage() for r in records))

    def test_the_copies_of_planned_workouts_are_kept_no_longer_than_the_analyses(self):
        cfg = self.cfg(ANALYSIS_STORE="on")
        with mock.patch.object(local_db.SqliteWorkoutCopies, "retention", return_value=0) as retention:
            feature_startup.local_upkeep_round(cfg, None, profile=lambda guard: "777")
        retention.assert_called_once()

    def test_no_profile_yet_asks_again_sooner(self):
        cfg = self.cfg()
        self.assertFalse(feature_startup.local_upkeep_round(cfg, None, profile=lambda guard: None))
        self.assertFalse(local_db.store("plan", self.path).account_bound())

    def test_a_failed_read_with_a_bound_account_asks_again_sooner(self):
        """A cooldown, no network or an expired login at start: the check comes in 15 minutes, not 24 hours."""
        cfg = self.cfg()
        self.assertTrue(feature_startup.local_upkeep_round(cfg, None, profile=lambda guard: "777"))
        plans = local_db.store("plan", self.path)
        fp = plans.account_fp("777")
        self.assertFalse(feature_startup.local_upkeep_round(cfg, None, profile=lambda guard: None))
        self.assertEqual(plans.history_account(), fp, "the bound account is kept")

    def test_without_the_plan_tools_garmin_is_not_asked(self):
        cfg = self.cfg(PLAN_TOOLS=None, PLAN_TRACKING=None, ACTIVITY_FEEDBACK=None)
        asked = []
        self.assertTrue(feature_startup.local_upkeep_round(cfg, None, profile=lambda guard: asked.append(1)))
        self.assertEqual(asked, [])

    def test_a_failure_is_one_warning_without_values(self):
        cfg = self.cfg()
        with (
            mock.patch.object(local_db, "store", side_effect=ps.StoreError("local database: cannot open the file")),
            captured_records() as records,
        ):
            feature_startup.local_upkeep_round(cfg, None, profile=lambda guard: "777")
        self.assertEqual([r.getMessage() for r in records], ["local database: the upkeep failed (StoreError)"])

    def test_the_thread_runs_a_round_and_stops(self):
        cfg = self.cfg()
        stop, rounds = threading.Event(), []
        stop.set()
        with mock.patch.object(feature_startup, "local_upkeep_round", lambda f, g: rounds.append(g) or True):
            thread = feature_startup.start_local_upkeep(cfg, lambda: "guard", stop=stop)
            thread.join(10)
        self.assertTrue(thread.daemon)
        self.assertFalse(thread.is_alive())
        self.assertEqual(rounds, ["guard"])

    def test_the_first_round_waits_for_the_garmin_client(self):
        """upstream's main() makes the client after the thread starts: the account check must not run first."""
        cfg = self.cfg()
        stop, asks, seen = threading.Event(), [], []

        def client():
            asks.append(1)
            return "client" if len(asks) > 3 else None

        def round_(features, guard):
            seen.append(len(asks))
            stop.set()
            return True

        with (
            mock.patch.object(feature_startup, "LOCAL_CLIENT_POLL_S", 0.01),
            mock.patch.object(feature_startup, "local_upkeep_round", round_),
        ):
            thread = feature_startup.start_local_upkeep(cfg, lambda: None, stop=stop, client=client)
            thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(seen, [4], "one round, after the client was there")

    def test_no_client_in_time_still_runs_the_round(self):
        cfg = self.cfg()
        stop, rounds = threading.Event(), []

        def round_(features, guard):
            rounds.append(guard)
            stop.set()
            return False

        with (
            mock.patch.object(feature_startup, "LOCAL_CLIENT_POLL_S", 0.01),
            mock.patch.object(feature_startup, "local_upkeep_round", round_),
        ):
            thread = feature_startup.start_local_upkeep(
                cfg, lambda: "guard", stop=stop, client=lambda: None, wait_s=0.05
            )
            thread.join(10)
        self.assertEqual(rounds, ["guard"])

    def test_without_the_plan_tools_the_round_does_not_wait(self):
        cfg = self.cfg(PLAN_TOOLS=None, PLAN_TRACKING=None, ACTIVITY_FEEDBACK=None)
        stop, asks = threading.Event(), []
        stop.set()
        with mock.patch.object(feature_startup, "local_upkeep_round", lambda f, g: True):
            thread = feature_startup.start_local_upkeep(cfg, lambda: None, stop=stop, client=lambda: asks.append(1))
            thread.join(10)
        self.assertEqual(asks, [])


class Setup(Local):
    def test_the_check_in_and_analysis_setups_use_the_file(self):
        cfg = self.cfg()
        with captured_records() as records:
            feature_startup.start_checkin_setup(cfg).join(10)
            feature_startup.start_analysis_setup(cfg).join(10)
        self.assertEqual([r.getMessage() for r in records], ["check-in: on", "analysis store: on"])
        self.assertIsInstance(local_db.store("checkin", self.path), cs.MemoryCheckinStore)
        self.assertIsInstance(local_db.store("analysis", self.path), ast.MemoryAnalysisStore)

    def test_the_analysis_setup_rederives_older_rows_without_a_worker(self):
        """Review 1.4.1 K3: a local install has no worker; rows of an older metrics version come back at start."""
        import analysis_trend as at
        from test_analysis_store import run_extract

        # analyze_activity's own analyzer, whatever another module of this process left wired.
        self.addCleanup(ast.set_analyzer, ast._ANALYZER["analyzer"])
        ast.set_analyzer(None)
        analyze_activity._wire_store()
        analyzer = ast.analyzer()
        store = local_db.store("analysis", self.path)
        fp, _ = local_db.store("plan", self.path).bind_account("777")
        day = (dt.date.today() - dt.timedelta(days=3)).isoformat()
        extract = run_extract(day)
        row = ast.make_row(5, analyzer.rules_version, analyzer.derive(dict(extract)), extract)
        store.save(fp, {**row, "metrics_version": at.METRICS_VERSION - 1, "metrics": {}})
        self.assertEqual(len(store.stale(fp, analyzer.rules_version, at.METRICS_VERSION, 10)), 1)
        with captured_records() as records:
            feature_startup.start_analysis_setup(self.cfg()).join(10)
        self.assertIn("analysis store: re-derived 1 stored analysis(es), deleted 0", [r.getMessage() for r in records])
        fresh = local_db.store("analysis", self.path)
        self.assertEqual(fresh.stale(fp, analyzer.rules_version, at.METRICS_VERSION, 10), [])
        (got,) = fresh.trend_rows(fp, "run", dt.date.fromisoformat(day), dt.date.fromisoformat(day))
        self.assertEqual(got["metrics_version"], at.METRICS_VERSION)

    def test_the_rederive_needs_no_bound_account(self):
        """Review 1.4.1 C1: without the plan tools (key mode, or the bundle's box without them) nothing binds the
        account, and the start still re-derives the rows the analysis tool stored."""
        import analysis_trend as at
        from test_analysis_store import run_extract

        self.addCleanup(ast.set_analyzer, ast._ANALYZER["analyzer"])
        ast.set_analyzer(None)
        analyze_activity._wire_store()
        analyzer = ast.analyzer()
        cfg = self.cfg(PLAN_TOOLS=None, PLAN_TRACKING=None, ACTIVITY_FEEDBACK=None)
        self.assertFalse(feature_startup.plan_tools_wanted(cfg))
        store = local_db.store("analysis", self.path)
        fp = store.account_fp("777")
        day = (dt.date.today() - dt.timedelta(days=3)).isoformat()
        for aid in (5, 6):
            extract = run_extract(day)
            row = ast.make_row(aid, analyzer.rules_version, analyzer.derive(dict(extract)), extract)
            store.save(fp, {**row, "metrics_version": at.METRICS_VERSION - 1, "metrics": {}})
        feature_startup.local_upkeep_round(cfg, None, profile=lambda guard: "777")
        self.assertEqual(store.recorded_account(), (None, False))
        with captured_records() as records:
            feature_startup.start_analysis_setup(cfg).join(10)
        self.assertIn("analysis store: re-derived 2 stored analysis(es), deleted 0", [r.getMessage() for r in records])
        self.assertEqual(
            local_db.store("analysis", self.path).stale(fp, analyzer.rules_version, at.METRICS_VERSION, 10), []
        )


class LaunchStartup(Local):
    def setUp(self):
        super().setUp()
        self.launch = load_launch(self, Stubs().modules)
        self.launch._KEY_MODE = True  # no refresh lock on garminconnect here

    def test_setup_features_starts_the_local_pieces_and_nothing_of_postgres(self):
        cfg = self.cfg()
        with (
            mock.patch.object(self.launch, "_start_checkin_setup") as checkin,
            mock.patch.object(self.launch, "_start_analysis_setup") as analysis,
            mock.patch.object(self.launch, "_start_local_upkeep") as upkeep,
            mock.patch.object(self.launch, "_start_checkin_retention") as checkin_retention,
            mock.patch.object(self.launch, "_start_token_cleanup") as cleanup,
            mock.patch.object(self.launch, "_start_catch_up") as catch_up,
            mock.patch.object(self.launch, "_build_guard"),
            mock.patch.object(self.launch, "_configure_logging"),
            captured_records(),
        ):
            self.launch._setup_features(cfg, self.env(), frozenset({"get_stats"}))
        checkin.assert_called_once()
        analysis.assert_called_once()
        upkeep.assert_called_once_with(cfg)
        for not_called in (checkin_retention, cleanup, catch_up):
            not_called.assert_not_called()

    def test_check_config_needs_sqlite3_only(self):
        def run(has):
            with (
                mock.patch.object(self.launch, "allowed_tools", return_value=frozenset({"get_stats"})),
                mock.patch.object(self.launch, "_has_module", side_effect=has),
                contextlib.redirect_stderr(io.StringIO()) as err,
            ):
                return self.launch._check_config_cli(self.env()), err.getvalue()

        code, text = run(lambda name: name == "sqlite3")  # no psycopg: fine
        self.assertEqual(code, 0, text)
        self.assertNotIn(self.path, text)
        code, text = run(lambda name: False)
        self.assertEqual(code, 1)
        self.assertIn(feature_config.ERR_L6, text)


@unittest.skipUnless(HAVE_UPSTREAM, "needs upstream garmin_mcp on mcp 2.x")
class ToolPolicy(UpstreamCase):
    def setUp(self):
        super().setUp()
        self.launch = load_launch(self, Stubs().modules)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "coach.db")

    def test_plan_tracking_and_check_ins_without_history_search_and_never_plan_commit(self):
        env = {**FULL, "LOCAL_DB": self.path, **ALL}
        allowed = self.launch.allowed_tools(env)
        self.assertLessEqual(PLAN_TOOLS | {"log_feedback", "plan_activate", "log_checkin", "get_checkins"}, allowed)
        self.assertIn("get_metric_trend", allowed)
        self.assertFalse(allowed & self.launch.HISTORY_TOOLS)
        self.assertNotIn("plan_commit", allowed)
        self.assertNotIn("plan_cancel", allowed)


if __name__ == "__main__":
    unittest.main()
