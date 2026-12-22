"""Tests for garmin_notices.py: the owner's record of how the last Garmin calls ended, and how the call guard
feeds it.

    cd ext && python3 -B -m unittest discover -s tests -t tests -p test_garmin_notices.py
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import sys
import tempfile
import types
import unittest
from unittest import mock

import auth_config
import garmin_guard
import garmin_notices as n
import tool_errors

NOW = 1_796_000_000.0  # 2026-11-30 00:53:20 UTC
REAL_STATUS_PATH = n.status_path  # load_launch() stands a temporary folder in for it


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


class Groups(unittest.TestCase):
    def test_names_match_tool_errors_and_auth_config(self):
        self.assertEqual(
            (n.LOGIN, n.RATE_LIMITED, n.UNAVAILABLE),
            (tool_errors.LOGIN, tool_errors.RATE_LIMITED, tool_errors.UNAVAILABLE),
        )
        self.assertEqual(n.NO_DATA, tool_errors.NO_DATA)
        self.assertEqual(n.DEFAULT_AUTH_DB, auth_config.DEFAULT_AUTH_DB)
        self.assertEqual(set(n.GROUP_TEXT), set(n.GROUPS))
        self.assertEqual(set(n.GROUP_FIX), set(n.GROUPS))

    def test_notice_group(self):
        self.assertEqual(n.notice_group(None), "ok")
        self.assertEqual(n.notice_group(tool_errors.NO_DATA), "ok")
        for group in n.GROUPS:
            self.assertEqual(n.notice_group(group), group)
        for group in (tool_errors.BAD_INPUT, tool_errors.INTERNAL, "other"):
            self.assertIsNone(n.notice_group(group))


class Values(unittest.TestCase):
    def test_clean_drops_anything_odd(self):
        good = n.clean({"last_ok_at": NOW - 5, "last_fail_at": NOW - 1, "last_fail_group": "login"}, NOW)
        self.assertEqual(good, n.Outcomes(NOW - 5, NOW - 1, "login"))
        self.assertTrue(good.failing)
        for raw in (
            None,
            [],
            {"last_ok_at": "x"},
            {"last_ok_at": True},
            {"last_ok_at": float("inf")},
            {"last_ok_at": -1},
            {"last_ok_at": NOW + 10 * 86400},
            {"last_fail_at": NOW, "last_fail_group": "someone@example.com"},
            {"last_fail_at": None, "last_fail_group": "login"},
        ):
            with self.subTest(raw=raw):
                self.assertTrue(n.clean(raw, NOW).empty)

    def test_failing(self):
        self.assertFalse(n.Outcomes().failing)
        self.assertFalse(n.Outcomes(NOW, NOW - 1, "login").failing)
        self.assertTrue(n.Outcomes(None, NOW, "login").failing)
        self.assertTrue(n.Outcomes(NOW - 1, NOW, "unavailable").failing)

    def test_merge_keeps_the_latest_of_each(self):
        a = n.Outcomes(NOW - 10, NOW - 5, "login")
        b = n.Outcomes(NOW - 20, NOW - 2, "rate_limited")
        self.assertEqual(n.merge(a, None, b), n.Outcomes(NOW - 10, NOW - 2, "rate_limited"))
        self.assertEqual(n.merge(), n.Outcomes())

    def test_lines_hold_times_and_fixed_texts_only(self):
        self.assertEqual(n.lines(n.Outcomes(), NOW), ["No Garmin call recorded yet."])
        ok = n.lines(n.Outcomes(NOW - 30, None, None), NOW)
        self.assertEqual(ok[0], "Last Garmin success: 2026-11-30 00:52 UTC (just now)")
        self.assertEqual(ok[1], "Last Garmin failure: none recorded")
        self.assertEqual(len(ok), 2)
        bad = n.lines(n.Outcomes(NOW - 3 * 86400, NOW - 600, "login"), NOW)
        self.assertIn("(3 days ago)", bad[0])
        self.assertEqual(
            bad[1], "Last Garmin failure: 2026-11-30 00:43 UTC (10 minutes ago): Garmin login missing or expired"
        )
        self.assertTrue(bad[2].startswith("The last Garmin call failed. Log in to Garmin again"))
        # An older failure: shown, but no "failed" line.
        old = n.lines(n.Outcomes(NOW - 60, NOW - 5 * 3600, "rate_limited"), NOW)
        self.assertIn("(5 hours ago): Garmin rate limit", old[1])
        self.assertEqual(len(old), 2)

    def test_a_rate_limit_or_guard_pause_is_over_after_15_minutes(self):
        """Review 1.4.1 C4: a rate limit or a guard pause with no call after it stayed "failing now" for hours,
        though the guard lets calls through again 15 minutes after a rate limit. With no worker nothing calls
        Garmin until the user does. Such a failure is shown, without the warning, once 15 minutes have passed;
        a login failure stays a warning until a call works."""
        self.assertEqual(n.PAUSE_OVER_S, garmin_guard.LIVE_PAUSE[garmin_guard.RATE_LIMITED])
        for group in ("rate_limited", "guard_pause"):
            for ok in (None, NOW - 30 * 3600):
                with self.subTest(group=group, ok=ok):
                    fresh = n.Outcomes(ok, NOW - 600, group)
                    self.assertTrue(fresh.failing_now(NOW))
                    self.assertTrue(n.lines(fresh, NOW)[2].startswith("The last Garmin call failed. Wait"))
                    over = n.Outcomes(ok, NOW - 20 * 3600, group)
                    self.assertTrue(over.failing)  # still the last outcome
                    self.assertFalse(over.failing_now(NOW))
                    self.assertEqual(len(n.lines(over, NOW)), 2)
                    self.assertFalse(n.Outcomes(ok, NOW - n.PAUSE_OVER_S, group).failing_now(NOW))
        for group in ("login", "unavailable"):
            self.assertTrue(n.Outcomes(None, NOW - 20 * 3600, group).failing_now(NOW))
        self.assertFalse(n.Outcomes(NOW, NOW - 60, "login").failing_now(NOW))
        self.assertFalse(n.Outcomes().failing_now(NOW))


class File(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.path = os.path.join(self.dir, "data", n.FILE_NAME)

    def read(self):
        with open(self.path, encoding="utf-8") as f:
            return json.load(f)

    def test_status_path_beside_auth_db_else_local_folder(self):
        db = os.path.join(self.dir, "auth.sqlite")
        self.assertEqual(n.status_path({"AUTH_DB": db}), os.path.join(self.dir, n.FILE_NAME))
        with mock.patch.dict(os.environ, {"HOME": self.dir}):
            path = n.status_path({"AUTH_DB": os.path.join(self.dir, "missing", "auth.sqlite")})
        self.assertEqual(path, os.path.join(self.dir, ".local", "state", "coach-mcp-for-garmin", n.FILE_NAME))

    def test_recorder_writes_owner_only_and_throttles_successes(self):
        clock = Clock()
        r = n.Recorder(clock)
        r.attach_file(self.path)
        r.record("ok")
        self.assertEqual(self.read(), {"v": 1, "last_ok_at": NOW, "last_fail_at": None, "last_fail_group": None})
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        clock.t += 30
        r.record("ok")
        self.assertEqual(self.read()["last_ok_at"], NOW, "a success within a minute is not written")
        self.assertEqual(r.outcomes().last_ok_at, NOW + 30, "but it counts in memory")
        clock.t += 1
        r.record("login")
        self.assertEqual(self.read()["last_fail_group"], "login", "a failure is always written")
        clock.t += 1
        r.record("ok")
        self.assertEqual(self.read()["last_ok_at"], NOW + 32, "the first success after a failure is written")
        r.record("bad_input")
        r.record("someone@example.com")
        self.assertEqual(r.outcomes(), n.Outcomes(NOW + 32, NOW + 31, "login"))
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.path))), [n.FILE_NAME])

    def test_without_os_fchmod_the_file_is_still_written(self):
        """Windows before Python 3.13 has no os.fchmod."""
        fchmod = os.fchmod
        del os.fchmod
        self.addCleanup(setattr, os, "fchmod", fchmod)
        r = n.Recorder(Clock())
        r.attach_file(self.path)
        r.record("login")
        self.assertEqual(self.read()["last_fail_group"], "login")
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.path))), [n.FILE_NAME])

    def test_a_failed_write_closes_its_file_and_removes_it(self):
        opened = []
        real_mkstemp = tempfile.mkstemp

        def mkstemp(*args, **kwargs):
            fd, tmp = real_mkstemp(*args, **kwargs)
            opened.append(fd)
            return fd, tmp

        with (
            mock.patch.object(n.tempfile, "mkstemp", mkstemp),
            mock.patch.object(n.os, "fdopen", side_effect=OSError("no")),
        ):
            with self.assertRaises(OSError):
                n._write(self.path, n.Outcomes())
        self.assertEqual(len(opened), 1)
        with self.assertRaises(OSError):
            os.fstat(opened[0])  # closed
        self.assertEqual(os.listdir(os.path.dirname(self.path)), [])

    def test_attach_reads_an_earlier_run(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"v": 1, "last_ok_at": NOW - 100, "last_fail_at": NOW - 50, "last_fail_group": "unavailable"}, f)
        r = n.Recorder(Clock())
        r.attach_file(self.path)
        self.assertEqual(r.outcomes(), n.Outcomes(NOW - 100, NOW - 50, "unavailable"))
        self.assertEqual(n.load(os.path.join(self.dir, "nothing.json")), n.Outcomes())

    def test_a_write_that_fails_logs_one_line_and_never_raises(self):
        blocker = os.path.join(self.dir, "file")
        with open(blocker, "w", encoding="utf-8") as f:
            f.write("x")
        r = n.Recorder(Clock())
        r.attach_file(os.path.join(blocker, n.FILE_NAME))  # a folder under a file: cannot be made
        with self.assertLogs("garmin_ext.notices", "WARNING") as logs:
            r.record("login")
            r.record("rate_limited")
        self.assertEqual(len(logs.records), 1)
        self.assertNotIn(self.dir, logs.output[0])
        self.assertEqual(r.outcomes().last_fail_group, "rate_limited")


class Guard(unittest.TestCase):
    def make(self, state=None):
        self.clock = Clock()
        return garmin_guard.GarminGuard(state, zone="UTC", clock=self.clock)

    def test_the_guard_records_each_outcome(self):
        guard = self.make()
        guard.after_outcome(garmin_guard.TOOL, None)
        self.assertEqual(guard.outcomes(), n.Outcomes(NOW, None, None))
        self.clock.t += 1
        guard.after_outcome(garmin_guard.WORKER, tool_errors.UNAVAILABLE)
        self.assertEqual(guard.outcomes(), n.Outcomes(NOW, NOW + 1, "unavailable"))
        self.clock.t += 1
        guard.after_outcome(garmin_guard.TOOL, tool_errors.BAD_INPUT)  # not about Garmin access
        guard.after_outcome(garmin_guard.TOOL, tool_errors.INTERNAL)
        self.assertEqual(guard.outcomes(), n.Outcomes(NOW, NOW + 1, "unavailable"))
        guard.after_outcome(garmin_guard.TOOL, tool_errors.NO_DATA)  # Garmin answered
        self.assertFalse(guard.outcomes().failing)

    def test_a_live_call_the_guard_refuses_is_a_guard_pause(self):
        guard = self.make()
        with self.assertLogs("garmin_ext.guard", "WARNING"):
            guard.after_outcome(garmin_guard.TOOL, tool_errors.RATE_LIMITED)
        self.assertEqual(guard.outcomes().last_fail_group, "rate_limited")
        self.clock.t += 5
        with self.assertRaises(garmin_guard.GuardBlocked):
            guard.before_call(garmin_guard.TOOL)
        self.assertEqual(guard.outcomes(), n.Outcomes(None, NOW + 5, "guard_pause"))

    def test_a_worker_refusal_is_not_recorded(self):
        guard = self.make()
        with self.assertRaises(garmin_guard.GuardBlocked):  # the quiet window or the bucket: normal pacing
            for _ in range(3):
                guard.before_call(garmin_guard.WORKER)
        self.assertTrue(guard.outcomes().empty)

    def test_shared_outcomes_are_merged_and_a_broken_state_never_breaks_a_call(self):
        class Shared(garmin_guard.MemoryState):
            def __init__(self):
                super().__init__()
                self.recorded = []

            def record_outcome(self, at, group):
                self.recorded.append((at, group))

            def get_outcomes(self):
                return n.Outcomes(NOW - 100, NOW + 50, "login")

        shared = Shared()
        guard = self.make(shared)
        guard.after_outcome(garmin_guard.TOOL, None)
        self.assertEqual(shared.recorded, [(NOW, "ok")])
        self.assertEqual(guard.outcomes(), n.Outcomes(NOW, NOW + 50, "login"))

        class Broken(garmin_guard.MemoryState):
            def record_outcome(self, at, group):
                raise ConnectionError("down")

            def get_outcomes(self):
                raise ConnectionError("down")

        guard = self.make(Broken())
        with self.assertLogs("garmin_ext.guard", "WARNING"):
            guard.after_outcome(garmin_guard.TOOL, tool_errors.LOGIN)
        self.assertEqual(guard.outcomes().last_fail_group, "login")


class StatusCommand(unittest.TestCase):
    """launch.py --garmin-status: the file (and the Postgres row with history on), times and fixed texts only."""

    def setUp(self):
        from test_launch_support import Stubs, load_launch

        self.launch = load_launch(self, Stubs().modules)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = {"AUTH_DB": os.path.join(tmp.name, "auth.sqlite"), "GARMIN_AUTH": "full", "REPORT_TZ": "UTC"}
        self.path = n.status_path(self.env)

    def run_cli(self, env):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.launch._garmin_status_cli(env)
        return code, out.getvalue()

    def test_nothing_recorded(self):
        self.assertEqual(self.run_cli(self.env), (0, "No Garmin call recorded yet.\n"))

    def test_a_local_install_keeps_the_file_in_the_home_folder(self):
        # Security review X9: over stdio with no AUTH_DB, never AUTH_DB's default /data, even when it exists.
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        data = os.path.join(home.name, "data")
        os.mkdir(data)
        local = os.path.join(home.name, ".local", "state", "coach-mcp-for-garmin", n.FILE_NAME)
        with (
            mock.patch.object(n, "status_path", REAL_STATUS_PATH),
            mock.patch.object(n, "DEFAULT_AUTH_DB", os.path.join(data, "auth.sqlite")),
            mock.patch.dict(os.environ, {"HOME": home.name, "USERPROFILE": home.name}),
        ):
            for transport in (None, "stdio", " STDIO "):
                env = {} if transport is None else {"GARMIN_MCP_TRANSPORT": transport}
                with self.subTest(transport=transport):
                    self.assertEqual(self.launch._status_path(env), local)
            self.assertEqual(n.status_path({}), os.path.join(data, n.FILE_NAME))  # what the image's server uses
            image = {"GARMIN_MCP_TRANSPORT": "streamable-http"}
            self.assertEqual(self.launch._status_path(image), os.path.join(data, n.FILE_NAME))
            # An AUTH_DB set over stdio is the user's own choice, and is kept.
            self.assertEqual(
                self.launch._status_path({"GARMIN_MCP_TRANSPORT": "stdio", **self.env}),
                os.path.join(os.path.dirname(self.env["AUTH_DB"]), n.FILE_NAME),
            )

    def test_failing_exits_1(self):
        r = n.Recorder()
        r.attach_file(self.path)
        r.record("ok", NOW - 100)
        r.record("login", NOW - 10)
        code, out = self.run_cli(self.env)
        self.assertEqual(code, 1)
        self.assertIn("Garmin login missing or expired", out)
        self.assertIn("The last Garmin call failed.", out)
        r.record("ok", NOW)
        self.assertEqual(self.run_cli(self.env)[0], 0)

    def test_an_old_rate_limit_exits_0(self):
        # Review 1.4.1 C4: NOW is past by days; the guard lets calls through 15 minutes after a rate limit.
        r = n.Recorder()
        r.attach_file(self.path)
        r.record("ok", NOW - 100)
        r.record("rate_limited", NOW - 10)
        r.record("guard_pause", NOW)
        code, out = self.run_cli(self.env)
        self.assertEqual(code, 0)
        self.assertIn("calls paused by the server's call guard after a rate limit", out)
        self.assertNotIn("failed.", out)

    def test_an_unreadable_database_is_one_line_without_the_dsn(self):
        dsn = "postgresql://coach:TEST-ONLY-pw@db.invalid:5432/coach"
        env = dict(self.env, HISTORY_SEARCH="on", DATABASE_URL=dsn)
        fake = mock.Mock()
        fake.PgSharedState.side_effect = ConnectionError("cannot reach " + dsn)
        with mock.patch.dict("sys.modules", {"garmin_guard_pg": fake}):
            code, out = self.run_cli(env)
        self.assertEqual(code, 0)
        self.assertIn("The shared record in Postgres was not read (ConnectionError)", out)
        self.assertNotIn("TEST-ONLY", out)

    def test_main_takes_the_flag(self):
        with mock.patch.object(self.launch, "_garmin_status_cli", return_value=1) as cli:
            with self.assertRaises(SystemExit) as cm:
                self.launch.main(["--garmin-status"])
        self.assertEqual(cm.exception.code, 1)
        cli.assert_called_once()


class Readyz(unittest.TestCase):
    """/readyz's body, over a stand-in for upstream's module (the real one: test_launch_signin.py)."""

    def setUp(self):
        self.outcomes, self.code = n.Outcomes(), 200
        self.module = types.ModuleType("garmin_mcp")
        self.module._readiness = lambda client: (self.code, {"status": client})
        patcher = mock.patch.dict(sys.modules, {"garmin_mcp": self.module})
        patcher.start()
        self.addCleanup(patcher.stop)
        n.install_readyz(lambda: self.outcomes, clock=lambda: NOW)

    def ask(self):
        return self.module._readiness("ready")

    def test_a_login_that_expired_since_the_start_is_named_and_the_status_stays_200(self):
        self.assertEqual(self.ask(), (200, {"status": "ready"}))
        self.outcomes = n.Outcomes(NOW - 5, NOW + 5, n.LOGIN)
        self.assertEqual(self.ask(), (200, {"status": "ready", "garmin_login": "expired"}))
        self.outcomes = n.Outcomes(NOW + 9, NOW + 5, n.LOGIN)  # a call worked again
        self.assertEqual(self.ask(), (200, {"status": "ready"}))

    def test_nothing_else_shows_to_a_stranger(self):
        for group in (n.RATE_LIMITED, n.UNAVAILABLE, n.GUARD_PAUSE):
            self.outcomes = n.Outcomes(NOW + 1, NOW + 5, group)
            self.assertEqual(self.ask(), (200, {"status": "ready"}), group)

    def test_a_failure_before_this_start_is_over(self):
        self.outcomes = n.Outcomes(None, NOW - 1, n.LOGIN)  # the owner signed in again and the server restarted
        self.assertEqual(self.ask(), (200, {"status": "ready"}))

    def test_not_ready_stays_as_upstream_says_it(self):
        self.code = 503
        self.outcomes = n.Outcomes(None, NOW + 5, n.LOGIN)
        self.assertEqual(self.ask(), (503, {"status": "ready"}))

    def test_a_failing_record_never_breaks_the_probe_and_installing_twice_is_harmless(self):
        def broken():
            raise RuntimeError("no record")

        n.install_readyz(broken)
        self.assertEqual(self.ask(), (200, {"status": "ready"}))
        n.install_readyz(lambda: n.Outcomes(None, NOW + 5, n.LOGIN), clock=lambda: NOW)
        self.assertEqual(self.ask()[1], {"status": "ready", "garmin_login": "expired"})

    def test_a_moved_upstream_function_fails_the_build(self):
        del self.module._readiness
        with self.assertRaisesRegex(RuntimeError, "_readiness"):
            n.install_readyz(lambda: self.outcomes)


if __name__ == "__main__":
    unittest.main()
