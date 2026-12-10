"""Tests for garmin_guard.py: the cooldown, live calls first, the shared bucket, the quiet window and the
refresh lock.

    cd ext && python -m unittest discover -s tests -t tests -p "test_garmin_guard*.py" -v

Standard library only: a fake clock, MemoryState, and a fake shared state that two guards (two "processes")
use together. garminconnect's refresh is replaced by a stand-in class when garminconnect is missing.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import stat
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
import zoneinfo

import garmin_guard as gg

ZONE = "Europe/London"


def at(hour, minute=0, day=24):
    """Epoch seconds of 2026-11-<day> hour:minute in ZONE (inside the workers' window from 12 to 22)."""
    return datetime.datetime(2026, 11, day, hour, minute, tzinfo=zoneinfo.ZoneInfo(ZONE)).timestamp()


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now

    def tick(self, seconds):
        self.now += seconds


class SharedFake(gg.MemoryState):
    """A shared state two guards use, like Postgres for two processes; `broken` makes every call raise."""

    def __init__(self, clock):
        super().__init__(clock)
        self.broken = False
        self.calls = []
        self.forces = []  # heartbeat_live's force, call by call

    def _check(self, name):
        self.calls.append(name)
        if self.broken:
            raise ConnectionError("db down")

    def get_cooldowns(self):
        self._check("get_cooldowns")
        return super().get_cooldowns()

    def set_cooldown(self, until, group):
        self._check("set_cooldown")
        return super().set_cooldown(until, group)

    def clear_cooldown(self, group):
        self._check("clear_cooldown")
        return super().clear_cooldown(group)

    def heartbeat_live(self, force=False):
        self._check("heartbeat_live")
        self.forces.append(force)
        return super().heartbeat_live(force=force)

    def last_live(self):
        self._check("last_live")
        return super().last_live()

    def take_token(self, now):
        self._check("take_token")
        return super().take_token(now)


def quiet_logs(test):
    logger = logging.getLogger("garmin_ext.guard")
    saved = logger.disabled
    logger.disabled = True
    test.addCleanup(setattr, logger, "disabled", saved)


class Cooldown(unittest.TestCase):
    def setUp(self):
        quiet_logs(self)
        self.clock = Clock(at(13))
        self.guard = gg.GarminGuard(zone=ZONE, clock=self.clock)

    def test_nothing_blocks_at_first(self):
        self.guard.before_call("tool")
        self.guard.before_call("worker")

    def test_a_live_rate_limit_stops_live_retries_for_15_minutes(self):
        self.guard.after_outcome("tool", "rate_limited")
        with self.assertRaises(gg.GuardBlocked) as cm:
            self.guard.before_call("tool")
        self.assertEqual(cm.exception.group, "rate_limited")
        self.assertEqual(cm.exception.until, self.clock.now + 15 * 60)
        self.assertEqual(str(cm.exception), "Garmin call refused by the call guard: rate_limited")
        self.clock.tick(15 * 60 - 1)
        with self.assertRaises(gg.GuardBlocked):
            self.guard.before_call("tool")
        self.clock.tick(1)
        self.guard.before_call("tool")

    def test_a_rate_limit_pauses_workers_6_hours(self):
        self.guard.after_outcome("tool", "rate_limited")
        self.clock.tick(5 * 3600)
        with self.assertRaises(gg.GuardBlocked) as cm:
            self.guard.before_call("worker")
        self.assertEqual(cm.exception.group, "rate_limited")
        self.clock.tick(3600)
        self.guard.before_call("worker")

    def test_login_pauses_workers_a_day_but_never_live_calls(self):
        self.guard.after_outcome("worker", "login")
        self.guard.before_call("tool")
        with self.assertRaises(gg.GuardBlocked) as cm:
            self.guard.before_call("worker")
        self.assertEqual((cm.exception.group, cm.exception.until), ("login", self.clock.now + 24 * 3600))

    def test_a_live_success_ends_a_login_cooldown(self):
        self.guard.after_outcome("tool", "login")
        self.guard.after_outcome("tool", None)
        self.clock.tick(gg.LIVE_QUIET)
        self.guard.before_call("worker")

    def test_a_live_success_leaves_a_rate_limit(self):
        self.guard.after_outcome("worker", "rate_limited")
        self.guard.after_outcome("tool", None)
        with self.assertRaises(gg.GuardBlocked):
            self.guard.before_call("worker")

    def test_other_groups_change_nothing(self):
        for group in ("bad_input", "no_data", "unavailable", "internal", "something"):
            self.guard.after_outcome("tool", group)
        self.guard.before_call("tool")
        self.guard.before_call("worker")

    def test_a_cooldown_is_never_shortened(self):
        self.guard.after_outcome("tool", "login")
        self.guard.after_outcome("tool", "rate_limited")  # ends earlier for workers: login's day is kept
        self.assertEqual(self.guard.cooldown()[1], "rate_limited", "live calls wait for the rate limit first")
        self.clock.tick(15 * 60)
        self.assertEqual(self.guard.cooldown(), (at(13) + 24 * 3600, "login"))
        with self.assertRaises(gg.GuardBlocked) as cm:
            self.guard.before_call("worker")
        self.assertEqual((cm.exception.group, cm.exception.until), ("login", at(13) + 24 * 3600))

    def test_an_expired_login_then_a_429_still_blocks_live_calls_15_minutes(self):
        """The likeliest order: the login expired, then the setup page's sign-in met a rate limit."""
        self.guard.after_outcome("tool", "login")
        self.clock.tick(60)
        self.guard.after_outcome("tool", "rate_limited")
        with self.assertRaises(gg.GuardBlocked) as cm:
            self.guard.before_call("tool")
        self.assertEqual((cm.exception.group, cm.exception.until), ("rate_limited", self.clock.now + 15 * 60))
        self.clock.tick(15 * 60 - 1)
        with self.assertRaises(gg.GuardBlocked):
            self.guard.before_call("tool")
        self.clock.tick(1)
        self.guard.before_call("tool")

    def test_a_login_failure_never_ends_a_running_rate_limit_block(self):
        self.guard.after_outcome("tool", "rate_limited")
        start = self.clock.now
        self.clock.tick(60)
        self.guard.after_outcome("worker", "login")
        with self.assertRaises(gg.GuardBlocked) as cm:
            self.guard.before_call("tool")
        self.assertEqual((cm.exception.group, cm.exception.until), ("rate_limited", start + 15 * 60))

    def test_a_live_success_ends_the_login_pause_only(self):
        self.guard.after_outcome("worker", "rate_limited")
        self.clock.tick(15 * 60)
        self.guard.after_outcome("worker", "login")
        self.guard.after_outcome("tool", None)  # the login works again; the rate limit's 6 h stay
        with self.assertRaises(gg.GuardBlocked) as cm:
            self.guard.before_call("worker")
        self.assertEqual(cm.exception.group, "rate_limited")
        self.clock.tick(6 * 3600 - 15 * 60)
        self.guard.before_call("worker")

    def test_a_429_never_clears_a_login_pause(self):
        self.guard.after_outcome("worker", "login")
        self.guard.after_outcome("worker", "rate_limited")
        self.clock.tick(6 * 3600)
        with self.assertRaises(gg.GuardBlocked) as cm:
            self.guard.before_call("worker")
        self.assertEqual(cm.exception.group, "login")

    def test_unknown_caller(self):
        with self.assertRaises(ValueError):
            self.guard.before_call("cron")


class LiveFirst(unittest.TestCase):
    def setUp(self):
        quiet_logs(self)
        self.clock = Clock(at(13))
        self.guard = gg.GarminGuard(zone=ZONE, clock=self.clock)

    def test_a_running_live_call_keeps_workers_out(self):
        self.guard.live_call_started()
        self.assertEqual(self.guard._live_in_flight, 1)
        with self.assertRaises(gg.GuardBlocked) as cm:
            self.guard.before_call("worker")
        self.assertEqual(cm.exception.group, gg.LIVE_BUSY)
        self.guard.live_call_finished()
        self.clock.tick(gg.LIVE_QUIET - 1)
        with self.assertRaises(gg.GuardBlocked):
            self.guard.before_call("worker")
        self.clock.tick(1)
        self.guard.before_call("worker")

    def test_finished_never_goes_negative(self):
        self.guard.live_call_finished()
        self.assertEqual(self.guard._live_in_flight, 0)


class SharedAcrossProcesses(unittest.TestCase):
    """Two guards on one shared state: the app (live calls) and a worker."""

    def setUp(self):
        quiet_logs(self)
        self.clock = Clock(at(13))
        self.shared = SharedFake(self.clock)
        self.app = gg.GarminGuard(self.shared, zone=ZONE, clock=self.clock)
        self.worker = gg.GarminGuard(self.shared, zone=ZONE, clock=self.clock)

    def test_a_live_429_stops_the_workers(self):
        self.app.after_outcome("tool", "rate_limited")
        with self.assertRaises(gg.GuardBlocked) as cm:
            self.worker.before_call("worker")
        self.assertEqual(cm.exception.group, "rate_limited")

    def test_a_worker_429_stops_live_retries(self):
        self.worker.after_outcome("worker", "rate_limited")
        with self.assertRaises(gg.GuardBlocked) as cm:
            self.app.before_call("tool")
        self.assertEqual(cm.exception.group, "rate_limited")
        self.clock.tick(15 * 60)
        self.app.before_call("tool")

    def test_a_worker_login_failure_never_ends_the_apps_rate_limit_block(self):
        self.app.after_outcome("tool", "rate_limited")
        start = self.clock.now
        self.clock.tick(30)
        self.worker.after_outcome("worker", "login")
        self.clock.tick(gg.SHARED_READ_EVERY)  # the app rereads the shared state
        with self.assertRaises(gg.GuardBlocked) as cm:
            self.app.before_call("tool")
        self.assertEqual((cm.exception.group, cm.exception.until), ("rate_limited", start + 15 * 60))

    def test_a_worker_429_after_a_login_failure_stops_live_retries(self):
        self.worker.after_outcome("worker", "login")
        self.clock.tick(30)
        self.worker.after_outcome("worker", "rate_limited")
        with self.assertRaises(gg.GuardBlocked) as cm:
            self.app.before_call("tool")
        self.assertEqual((cm.exception.group, cm.exception.until), ("rate_limited", self.clock.now + 15 * 60))
        self.app.after_outcome("tool", None)  # a live success ends the login pause, not the rate limit
        with self.assertRaises(gg.GuardBlocked) as cm:
            self.worker.before_call("worker")
        self.assertEqual(cm.exception.group, "rate_limited")

    def test_the_live_path_rereads_the_shared_cooldown_at_most_every_15_s(self):
        self.app.before_call("tool")
        reads = self.shared.calls.count("get_cooldowns")
        self.app.before_call("tool")
        self.assertEqual(self.shared.calls.count("get_cooldowns"), reads)
        self.clock.tick(gg.SHARED_READ_EVERY)
        self.app.before_call("tool")
        self.assertEqual(self.shared.calls.count("get_cooldowns"), reads + 1)

    def test_a_live_call_in_the_app_keeps_the_worker_out(self):
        self.app.live_call_started()
        self.app.live_call_finished()
        with self.assertRaises(gg.GuardBlocked) as cm:
            self.worker.before_call("worker")
        self.assertEqual(cm.exception.group, gg.LIVE_BUSY)

    def test_a_long_live_call_keeps_the_other_process_worker_out(self):
        """The heartbeat is rewritten while a live call runs and at its end, so a worker in another
        process takes no token during a long live call or in the LIVE_QUIET seconds after it."""
        self.app.live_call_started()
        self.clock.tick(90)  # a long live call: the start heartbeat alone is too old now
        self.assertTrue(self.app.refresh_live())
        with self.assertRaises(gg.GuardBlocked) as cm:
            self.worker.before_call("worker")
        self.assertEqual(cm.exception.group, gg.LIVE_BUSY)
        self.clock.tick(30)
        self.app.live_call_finished()  # written at the end too
        self.assertFalse(self.app.refresh_live(), "nothing runs: no heartbeat")
        self.clock.tick(gg.LIVE_QUIET - 1)
        with self.assertRaises(gg.GuardBlocked):
            self.worker.before_call("worker")
        self.clock.tick(1)
        self.worker.before_call("worker")
        self.assertGreaterEqual(self.shared.calls.count("heartbeat_live"), 3)
        # The start's write may be skipped by a state that wrote a moment ago; the end's is forced.
        self.assertIs(self.shared.forces[0], False)
        self.assertIn(True, self.shared.forces)

    def test_the_background_heartbeat_thread_runs_only_while_live_calls_do(self):
        self.app.live_call_started()
        thread = self.app._beat_thread
        self.assertTrue(thread is not None and thread.is_alive())
        self.app.live_call_finished()
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        # Without a shared state nothing runs in the background (the worker sees this process's count).
        alone = gg.GarminGuard(zone=ZONE, clock=self.clock)
        alone.live_call_started()
        self.assertIsNone(alone._beat_thread)
        alone.live_call_finished()

    def test_two_workers_never_exceed_the_bucket(self):
        other = gg.GarminGuard(self.shared, zone=ZONE, clock=self.clock)
        taken = 0
        for _ in range(100):  # 100 tries each, one second apart
            for guard in (self.worker, other):
                try:
                    guard.before_call("worker")
                    taken += 1
                except gg.GuardBlocked as exc:
                    self.assertEqual(exc.group, gg.BUCKET)
            self.clock.tick(1)
        self.assertEqual(taken, 20)  # one every 5 s over 100 s

    def test_the_daily_cap(self):
        taken = 0
        start = self.clock.now
        while self.clock.now < start + 8 * 3600:  # 13:00 to 21:00
            try:
                self.worker.before_call("worker")
                taken += 1
            except gg.GuardBlocked:
                pass
            self.clock.tick(gg.BUCKET_SPACING)
        self.assertEqual(taken, gg.BUCKET_DAILY_MAX)

    def test_the_daily_cap_waits_for_the_next_window(self):
        """At the cap the refusal says daily_cap until the next 12:00 local, not 5 s later."""
        for _ in range(gg.BUCKET_DAILY_MAX):
            self.worker.before_call("worker")
            self.clock.tick(gg.BUCKET_SPACING)
        with self.assertRaises(gg.GuardBlocked) as cm:
            self.worker.before_call("worker")
        self.assertEqual((cm.exception.group, cm.exception.until), (gg.DAILY_CAP, at(12, day=25)))
        self.clock.now = at(12, day=25)
        self.worker.before_call("worker")  # a new local day

    def test_a_state_with_take_token_only_still_works(self):
        class Old:
            def get_cooldown(self):
                return None, None

            def last_live(self):
                return None

            def take_token(self, now):
                return False

        with self.assertRaises(gg.GuardBlocked) as cm:
            gg.GarminGuard(Old(), zone=ZONE, clock=self.clock).before_call("worker")
        self.assertEqual((cm.exception.group, cm.exception.until), (gg.BUCKET, self.clock.now + gg.BUCKET_SPACING))

    def test_threads_never_exceed_the_bucket(self):
        taken = []
        lock = threading.Lock()

        def run():
            for _ in range(50):
                try:
                    self.worker.before_call("worker")
                except gg.GuardBlocked:
                    continue
                with lock:
                    taken.append(1)

        threads = [threading.Thread(target=run) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(taken), 1)  # the clock never moves: one token

    def test_a_broken_shared_state_never_blocks_live_calls(self):
        self.shared.broken = True
        with self.assertLogs("garmin_ext.guard", "WARNING") as logs:
            logging.getLogger("garmin_ext.guard").disabled = False
            self.app.before_call("tool")
            self.app.live_call_started()
            beat = self.app._beat_thread
            self.app.after_outcome("tool", "rate_limited")
            self.app.live_call_finished()  # ends the heartbeat thread: none outlives the test
        if beat is not None:
            beat.join(timeout=2)
        self.assertTrue(any("ConnectionError" in line for line in logs.output))
        self.assertFalse(any("db down" in line for line in logs.output))
        # The in-memory copy still holds the cooldown.
        self.clock.tick(gg.SHARED_READ_EVERY)
        with self.assertRaises(gg.GuardBlocked):
            self.app.before_call("tool")

    def test_the_shared_error_is_logged_once(self):
        self.shared.broken = True
        logging.getLogger("garmin_ext.guard").disabled = False
        with self.assertLogs("garmin_ext.guard", "WARNING") as logs:
            for _ in range(5):
                self.app.before_call("tool")
                self.clock.tick(gg.SHARED_READ_EVERY)
            logging.getLogger("garmin_ext.guard").warning("end")
        self.assertEqual(sum("shared state failed" in line for line in logs.output), 1)

    def test_a_broken_shared_state_stops_the_worker(self):
        self.shared.broken = True
        with self.assertRaises(gg.GuardBlocked) as cm:
            self.worker.before_call("worker")
        self.assertEqual(cm.exception.group, gg.GUARD_UNAVAILABLE)

    def test_a_live_success_clears_a_shared_login_cooldown(self):
        self.worker.after_outcome("worker", "login")
        self.app.before_call("tool")  # reads the shared cooldown: login
        self.app.after_outcome("tool", None)
        self.clock.tick(gg.LIVE_QUIET)
        self.worker.before_call("worker")


class QuietWindow(unittest.TestCase):
    def setUp(self):
        quiet_logs(self)

    def test_workers_call_only_from_12_to_22_local(self):
        for hour, open_ in ((11, False), (12, True), (21, True), (22, False), (3, False)):
            clock = Clock(at(hour, 30 if hour == 21 else 0))
            guard = gg.GarminGuard(zone=ZONE, clock=clock)
            with self.subTest(hour=hour):
                if open_:
                    guard.before_call("worker")
                else:
                    with self.assertRaises(gg.GuardBlocked) as cm:
                        guard.before_call("worker")
                    self.assertEqual(cm.exception.group, gg.QUIET_WINDOW)
                    local = datetime.datetime.fromtimestamp(cm.exception.until, zoneinfo.ZoneInfo(ZONE))
                    self.assertEqual((local.hour, local.minute), (12, 0))
                guard.before_call("tool")  # live calls are never in a window

    def test_next_window_over_a_dst_change(self):
        zone = zoneinfo.ZoneInfo(ZONE)
        night = datetime.datetime(2026, 3, 28, 23, 0, tzinfo=zone).timestamp()  # the clocks go forward on the 29th
        start = datetime.datetime.fromtimestamp(gg.next_window_start(night, zone), zone)
        self.assertEqual((start.day, start.hour), (29, 12))

    def test_an_unknown_zone_is_utc(self):
        guard = gg.GarminGuard(
            zone="Mars/Olympus",
            clock=Clock(datetime.datetime(2026, 11, 24, 13, tzinfo=datetime.timezone.utc).timestamp()),
        )
        guard.before_call("worker")


class RefreshLock(unittest.TestCase):
    """install_refresh_lock() on a stand-in garminconnect.client.Client."""

    def setUp(self):
        saved = {name: sys.modules.get(name) for name in ("garminconnect", "garminconnect.client")}

        def restore():
            for name, mod in saved.items():
                if mod is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = mod
            gg._INSTALLED_REFRESH.clear()

        self.addCleanup(restore)
        self.active = 0
        self.max_active = 0
        test = self

        class Client:
            def _refresh_session(self):
                test.active += 1
                test.max_active = max(test.max_active, test.active)
                time.sleep(0.02)
                test.active -= 1
                return "refreshed"

        package = types.ModuleType("garminconnect")
        client = types.ModuleType("garminconnect.client")
        client.Client = Client
        package.client = client
        sys.modules["garminconnect"], sys.modules["garminconnect.client"] = package, client
        self.Client = Client

    def test_concurrent_refresh_is_serialised(self):
        lock = threading.Lock()
        refreshed = []
        self.assertTrue(gg.install_refresh_lock(lock, on_refreshed=refreshed.append))
        self.assertTrue(gg.install_refresh_lock(lock))  # twice: no double wrap
        clients = [self.Client() for _ in range(5)]
        threads = [threading.Thread(target=c._refresh_session) for c in clients]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(self.max_active, 1)
        self.assertEqual(self.Client._refresh_session.__wrapped__.__name__, "_refresh_session")
        self.assertEqual(self.Client()._refresh_session(), "refreshed")

    def test_a_failing_hook_never_breaks_the_refresh(self):
        def hook(client):
            raise RuntimeError("publish failed")

        gg.install_refresh_lock(threading.Lock(), on_refreshed=hook)
        with self.assertLogs("garmin_ext.guard", "WARNING"):
            self.assertEqual(self.Client()._refresh_session(), "refreshed")

    def test_without_garminconnect(self):
        sys.modules["garminconnect"] = None  # import fails
        sys.modules["garminconnect.client"] = None
        self.assertFalse(gg.install_refresh_lock(threading.Lock()))


class AtomicTokenDump(unittest.TestCase):
    """install_atomic_token_dump() on a stand-in garminconnect.client.Client with garminconnect's dump rules."""

    def setUp(self):
        saved = {name: sys.modules.get(name) for name in ("garminconnect", "garminconnect.client")}

        def restore():
            for name, mod in saved.items():
                if mod is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = mod

        self.addCleanup(restore)

        class Client:
            def __init__(self, token="t1"):
                self.token = token

            def dumps(self):
                return json.dumps({"di_token": self.token})

            def dump(self, path):
                raise AssertionError("the original dump ran")

        package = types.ModuleType("garminconnect")
        client = types.ModuleType("garminconnect.client")
        client.Client = Client
        package.client = client
        sys.modules["garminconnect"], sys.modules["garminconnect.client"] = package, client
        self.Client = Client
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def test_a_folder_gets_garmin_tokens_json_owner_only(self):
        self.assertTrue(gg.install_atomic_token_dump())
        self.assertTrue(gg.install_atomic_token_dump())  # twice: no double wrap
        folder = os.path.join(self.dir, "tokens")
        self.Client("one").dump(folder)  # a missing folder is created, as garminconnect does
        target = os.path.join(folder, "garmin_tokens.json")
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"di_token": "one"})
        self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o600)
        self.Client("two").dump(folder)
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"di_token": "two"})
        self.assertEqual(os.listdir(folder), ["garmin_tokens.json"])  # no temporary file left
        self.assertEqual(self.Client.dump.__wrapped__.__name__, "dump")

    def test_a_json_path_is_the_file_itself(self):
        gg.install_atomic_token_dump()
        target = os.path.join(self.dir, "mine.json")
        self.Client().dump(target)
        self.assertTrue(os.path.isfile(target))

    def test_a_failed_write_keeps_the_old_file_and_leaves_no_temporary_file(self):
        gg.install_atomic_token_dump()
        self.Client("old").dump(self.dir)
        target = os.path.join(self.dir, "garmin_tokens.json")
        with mock.patch.object(gg.os, "fsync", side_effect=OSError("disk full")):
            with self.assertLogs("garmin_ext.guard", "WARNING") as logs, self.assertRaises(OSError):
                self.Client("new").dump(self.dir)
        # garminconnect swallows the error after a refresh: this line is the only trace of a token never saved.
        self.assertEqual(
            [r.getMessage() for r in logs.records], ["call guard: the Garmin token file was not written (OSError)"]
        )
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"di_token": "old"})
        self.assertEqual(os.listdir(self.dir), ["garmin_tokens.json"])

    def test_the_folder_is_owner_only_whatever_it_was(self):
        """As garminconnect 0.3.5 and later do by themselves (the wrapper must not undo it)."""
        gg.install_atomic_token_dump()
        folder = os.path.join(self.dir, "tokens")
        os.mkdir(folder, 0o755)
        os.chmod(folder, 0o755)
        self.Client().dump(folder)
        self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
        new = os.path.join(self.dir, "a", "b")
        old_mask = os.umask(0)
        try:
            self.Client().dump(new)
        finally:
            os.umask(old_mask)
        self.assertEqual(stat.S_IMODE(os.stat(new).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(new, "garmin_tokens.json")).st_mode), 0o600)

    def test_the_librarys_token_path_check_and_lock_are_kept(self):
        """garminconnect 0.3.10 and later: client.token_file_path() refuses a symlinked token path, and dump()
        serialises the tokens while it holds Client._token_lock. The wrapper replaces dump() and keeps both."""
        import pathlib

        test = self
        seen = []

        def token_file_path(path):
            seen.append(path)
            if os.path.islink(path):
                raise ValueError("Token path must not be a symlink: <hidden>")
            return pathlib.Path(path) / "garmin_tokens.json"

        class LockedClient(self.Client):
            def __init__(self, token="t1"):
                super().__init__(token)
                self._token_lock = threading.RLock()

            def dumps(self):
                test.assertTrue(self._token_lock._is_owned())
                return super().dumps()

        sys.modules["garminconnect.client"].token_file_path = token_file_path
        sys.modules["garminconnect.client"].Client = LockedClient
        self.assertTrue(gg.install_atomic_token_dump())
        real = os.path.join(self.dir, "real")
        os.mkdir(real)
        client = LockedClient("locked")
        client.dump(real)
        with client._token_lock:  # the library's refresh calls dump() while it holds the lock
            client.dump(real)
        self.assertFalse(client._token_lock._is_owned())
        self.assertEqual(seen, [real, real])
        link = os.path.join(self.dir, "link")
        os.symlink(real, link)
        os.unlink(os.path.join(real, "garmin_tokens.json"))
        with self.assertLogs("garmin_ext.guard", "WARNING") as logs, self.assertRaises(ValueError):
            client.dump(link)
        self.assertEqual(os.listdir(real), [])  # nothing written through the link
        self.assertEqual(
            [r.getMessage() for r in logs.records], ["call guard: the Garmin token file was not written (ValueError)"]
        )

    def test_a_library_without_the_check_or_the_lock_still_works(self):
        """garminconnect 0.3.2: no token_file_path and no _token_lock."""
        self.assertFalse(hasattr(sys.modules["garminconnect.client"], "token_file_path"))
        gg.install_atomic_token_dump()
        client = self.Client("plain")
        self.assertFalse(hasattr(client, "_token_lock"))
        client.dump(self.dir)
        with open(os.path.join(self.dir, "garmin_tokens.json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"di_token": "plain"})

    def test_without_os_fchmod_the_token_is_still_saved(self):
        """Windows before Python 3.13 has no os.fchmod: the refreshed token must still reach the disk."""
        fchmod = os.fchmod
        del os.fchmod
        self.addCleanup(setattr, os, "fchmod", fchmod)
        gg.install_atomic_token_dump()
        self.Client("refreshed").dump(self.dir)
        with open(os.path.join(self.dir, "garmin_tokens.json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"di_token": "refreshed"})
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.dir, "garmin_tokens.json")).st_mode), 0o600)
        self.assertEqual(os.listdir(self.dir), ["garmin_tokens.json"])

    def test_without_garminconnect_or_dumps(self):
        del self.Client.dumps
        self.assertFalse(gg.install_atomic_token_dump())
        sys.modules["garminconnect"] = None
        sys.modules["garminconnect.client"] = None
        self.assertFalse(gg.install_atomic_token_dump())


class NoRetries(unittest.TestCase):
    """install_no_retries() on a stand-in garminconnect.Garmin (the real one: test_garmin_library.py)."""

    def setUp(self):
        saved = sys.modules.get("garminconnect")
        self.addCleanup(
            lambda: (
                sys.modules.pop("garminconnect", None)
                if saved is None
                else sys.modules.__setitem__("garminconnect", saved)
            )
        )

        class Garmin:
            def __init__(self, email=None, password=None, is_cn=False, retry_attempts=3):
                """Create a new class instance."""
                self.email, self.is_cn, self.retry_attempts = email, is_cn, retry_attempts

        package = types.ModuleType("garminconnect")
        package.Garmin = Garmin
        sys.modules["garminconnect"] = package
        self.Garmin = Garmin

    def test_every_garmin_built_afterwards_has_no_retries(self):
        import inspect

        before = self.Garmin()
        self.assertEqual(before.retry_attempts, 3)  # the library's default
        self.assertTrue(gg.install_no_retries())
        wrapped = self.Garmin.__init__
        self.assertTrue(gg.install_no_retries())  # twice: one wrapper
        self.assertIs(self.Garmin.__init__, wrapped)
        self.assertEqual(self.Garmin().retry_attempts, 0)
        self.assertEqual(self.Garmin("a@example.com", retry_attempts=5).retry_attempts, 0)  # whatever is asked
        self.assertEqual(self.Garmin(is_cn=True).is_cn, True)  # arguments pass
        self.assertEqual(before.retry_attempts, 3)  # a client built before is not touched
        # The constructor keeps its name, text and signature for whoever inspects it.
        self.assertEqual(wrapped.__doc__, "Create a new class instance.")
        self.assertIn("retry_attempts", inspect.signature(self.Garmin).parameters)

    def test_a_library_whose_constructor_has_no_such_argument(self):
        """garminconnect 0.3.2: nothing reads the attribute; setting it changes nothing."""

        class Old:
            def __init__(self, email=None):
                self.email = email

        sys.modules["garminconnect"].Garmin = Old
        self.assertTrue(gg.install_no_retries())
        self.assertEqual((Old("x").email, Old().retry_attempts), ("x", 0))

    def test_without_garminconnect(self):
        sys.modules["garminconnect"] = None  # import fails
        self.assertFalse(gg.install_no_retries())
        sys.modules["garminconnect"] = types.ModuleType("garminconnect")  # no Garmin class
        self.assertFalse(gg.install_no_retries())


class Answer:
    def __init__(self, status_code=200, body=None):
        self.status_code, self.body = status_code, body or {}

    def json(self):
        return self.body


class OneRequest(unittest.TestCase):
    """install_no_retries() on a stand-in library with garminconnect 0.3.21's two other loops: the re-send
    after a 401 and the three tries of a profile load (the real library: test_garmin_library.py)."""

    def setUp(self):
        saved = {
            name: sys.modules.get(name)
            for name in ("garminconnect", "garminconnect.client", "garminconnect.api", "garminconnect.api.base")
        }
        self.addCleanup(
            lambda: [
                sys.modules.pop(name, None) if module is None else sys.modules.__setitem__(name, module)
                for name, module in saved.items()
            ]
        )
        self.addCleanup(lambda warned=dict(gg._NAME_WARNED): gg._NAME_WARNED.update(warned))
        gg._NAME_WARNED["done"] = False
        test = self
        self.sent, self.script, self.slept = [], [], []

        class Session:
            def request(self, method, url, headers=None, **kwargs):
                test.sent.append((method, url, dict(headers or {})))
                answer = test.script.pop(0) if test.script else Answer()
                if isinstance(answer, BaseException):
                    raise answer
                return answer

        class Client:
            def __init__(self):
                self._api_session, self.token, self.refresh = Session(), "one", lambda: None

            def _run_request(self, method, path, **kwargs):
                answer = self._api_session.request(method, "https://x/" + path, headers={"Authorization": self.token})
                if answer.status_code == 401:
                    self.refresh()
                    answer = self._api_session.request(
                        method, "https://x/" + path, headers={"Authorization": self.token}
                    )
                if answer.status_code >= 400:
                    raise ConnectionError(f"API Error {answer.status_code}")
                return answer

        base = types.ModuleType("garminconnect.api.base")

        def _profile_fetch_error(exc, what, final):
            return ConnectionError(f"Failed to retrieve {what}") if final else None

        base._profile_fetch_error = _profile_fetch_error

        class Garmin:
            def __init__(self, retry_attempts=3):
                self.client, self.display_name, self.retry_attempts = Client(), None, retry_attempts

            def _load_social_profile(self):
                prof = None
                for attempt in range(3):
                    try:
                        prof = self.client._run_request("GET", "socialProfile").json()
                        if prof.get("displayName"):
                            break
                    except Exception as e:  # as the library does
                        error = base._profile_fetch_error(e, "social profile", final=attempt == 2)
                        if error is not None:
                            raise error from e
                    if attempt < 2:
                        test.slept.append(1)
                self.display_name = (prof or {}).get("displayName") or "fallback"

            def _load_profile_and_settings(self):
                self._load_social_profile()
                for _attempt in range(3):
                    if "userData" in self.client._run_request("GET", "settings").json():
                        return
                raise ValueError("Invalid user settings found")

        package, client, api = (
            types.ModuleType(name) for name in ("garminconnect", "garminconnect.client", "garminconnect.api")
        )
        package.Garmin, package.client, package.api = Garmin, client, api
        client.Client, api.base = Client, base
        sys.modules.update(
            {
                "garminconnect": package,
                "garminconnect.client": client,
                "garminconnect.api": api,
                "garminconnect.api.base": base,
            }
        )
        self.Garmin, self.Client, self.base = Garmin, Client, base

    def test_the_library_alone_sends_a_rejected_token_twice_and_asks_for_the_profile_three_times(self):
        garmin = self.Garmin()
        self.script[:] = [Answer(401), Answer(401)]
        with self.assertRaises(ConnectionError):
            garmin.client._run_request("GET", "a")
        self.assertEqual(len(self.sent), 2)
        del self.sent[:]
        self.script[:] = [Answer(500)] * 3
        with self.assertRaises(ConnectionError):
            garmin._load_social_profile()
        self.assertEqual((len(self.sent), self.slept), (3, [1, 1]))

    def test_a_rejected_token_goes_out_once_and_a_new_one_once_more(self):
        self.assertTrue(gg.install_no_retries())
        wrapped = self.Client._run_request
        self.assertTrue(gg.install_no_retries())  # twice: one wrapper
        self.assertIs(self.Client._run_request, wrapped)
        garmin = self.Garmin()
        self.script[:] = [Answer(401), Answer(200, {"late": True})]
        with self.assertRaisesRegex(ConnectionError, "API Error 401"):
            garmin.client._run_request("POST", "workout")
        self.assertEqual([(m, h["Authorization"]) for m, _, h in self.sent], [("POST", "one")])
        # The refresh worked: the second send carries another token and goes out.
        del self.sent[:]
        garmin.client.refresh = lambda: setattr(garmin.client, "token", "two")
        self.script[:] = [Answer(401), Answer(200, {"ok": True})]
        self.assertEqual(garmin.client._run_request("GET", "a").json(), {"ok": True})
        self.assertEqual([h["Authorization"] for _, _, h in self.sent], ["one", "two"])
        # Two calls with the same headers are two calls: each is sent.
        del self.sent[:]
        self.script[:] = [Answer(200, {"n": 1}), Answer(200, {"n": 2})]
        self.assertEqual([garmin.client._run_request("GET", "a").json()["n"] for _ in range(2)], [1, 2])
        self.assertEqual(len(self.sent), 2)
        # A first send that raised leaves nothing to give again.
        self.script[:] = [TimeoutError("slow")]
        with self.assertRaises(TimeoutError):
            garmin.client._run_request("GET", "a")
        self.assertEqual(len(self.sent), 3)

    def test_a_profile_load_is_one_request_per_url(self):
        self.assertTrue(gg.install_no_retries())
        garmin = self.Garmin()
        self.script[:] = [Answer(500)] * 3
        with self.assertRaisesRegex(ConnectionError, "Failed to retrieve social profile"):
            garmin._load_social_profile()
        self.assertEqual((len(self.sent), self.slept), (1, []))
        # No display name in the answer: the library's three tries read the one answer, then fall back.
        del self.sent[:]
        self.script[:] = [Answer(200, {"fullName": "x"}), Answer(200, {"displayName": "never asked"})]
        garmin._load_social_profile()
        self.assertEqual((len(self.sent), garmin.display_name), (1, "fallback"))
        # The login's load: the profile and the settings, once each, also when the settings are no settings.
        del self.sent[:]
        self.script[:] = [Answer(200, {"displayName": "MyName"}), Answer(200, {}), Answer(200, {"userData": {}})]
        with self.assertRaisesRegex(ValueError, "Invalid user settings"):
            garmin._load_profile_and_settings()
        self.assertEqual([url for _, url, _ in self.sent], ["https://x/socialProfile", "https://x/settings"])
        # Outside a load the library's own judgement stands (final is what the caller says).
        self.assertIsNone(self.base._profile_fetch_error(ValueError("x"), "social profile", False))
        # The next load asks again: nothing is remembered between loads.
        del self.sent[:]
        self.script[:] = [Answer(200, {"displayName": "Other"})]
        garmin._load_social_profile()
        self.assertEqual((len(self.sent), garmin.display_name), (1, "Other"))

    def test_a_display_name_the_path_guard_refuses_is_warned_about_once_without_the_name(self):
        self.assertTrue(gg.install_no_retries())
        garmin = self.Garmin()
        self.script[:] = [Answer(200, {"displayName": "50%off#1"}), Answer(200, {"displayName": "50%off#1"})]
        with self.assertLogs("garmin_ext.guard", "WARNING") as logs:
            garmin._load_social_profile()
            garmin._load_social_profile()
        (record,) = logs.records
        self.assertIn("display name holds a percent sign and a hash sign", record.getMessage())
        self.assertNotIn("50", record.getMessage())
        gg._NAME_WARNED["done"] = False
        for fine in ("MyName", "first..last", "Ívar", "a b", "", None, 7):
            with self.subTest(name=fine), self.assertNoLogs("garmin_ext.guard", "WARNING"):
                gg.warn_display_name(fine)

    def test_a_library_without_these_loops_still_gets_the_constructor_switch(self):
        del sys.modules["garminconnect"].api, sys.modules["garminconnect.api"], sys.modules["garminconnect.api.base"]
        del self.Client._run_request
        with self.assertNoLogs("garmin_ext.guard", "WARNING"):
            self.assertTrue(gg.install_no_retries())
        self.assertEqual(self.Garmin().retry_attempts, 0)
        with self.assertRaisesRegex(RuntimeError, "garminconnect changed where it retries"):
            gg.check_retry_hooks()


class FreshPoolAfterIdle(unittest.TestCase):
    """An API session idle for STALE_AFTER_S gets its pooled connections closed before the next call."""

    def setUp(self):
        self.now = [1000.0]
        saved_clock, saved_use = gg._pool_clock, dict(gg._POOL_USE)
        gg._pool_clock = lambda: self.now[0]
        gg._POOL_USE.clear()
        self.addCleanup(
            lambda: (setattr(gg, "_pool_clock", saved_clock), gg._POOL_USE.clear(), gg._POOL_USE.update(saved_use))
        )
        test = self
        self.closed = 0

        class Session:
            def close(self):
                test.closed += 1

        self.session = Session()

    def call(self):
        gg._fresh_pool_enter(self.session)
        gg._fresh_pool_exit(self.session)

    def test_first_call_and_recent_use_keep_the_pool(self):
        self.call()
        self.now[0] += gg.STALE_AFTER_S - 1
        self.call()
        self.assertEqual(self.closed, 0)

    def test_idle_session_is_closed_once(self):
        self.call()
        self.now[0] += gg.STALE_AFTER_S
        self.call()
        self.call()
        self.assertEqual(self.closed, 1)

    def test_idle_is_counted_from_the_end_of_the_last_call(self):
        gg._fresh_pool_enter(self.session)
        self.now[0] += gg.STALE_AFTER_S * 2
        gg._fresh_pool_exit(self.session)
        self.now[0] += gg.STALE_AFTER_S - 1
        self.call()
        self.assertEqual(self.closed, 0)

    def test_a_call_in_flight_keeps_the_pool(self):
        gg._fresh_pool_enter(self.session)
        self.now[0] += gg.STALE_AFTER_S * 2
        gg._fresh_pool_enter(self.session)
        self.assertEqual(self.closed, 0)
        gg._fresh_pool_exit(self.session)
        gg._fresh_pool_exit(self.session)
        self.now[0] += gg.STALE_AFTER_S
        self.call()
        self.assertEqual(self.closed, 1)

    def test_a_session_that_cannot_close_still_sends(self):
        self.session.close = lambda: (_ for _ in ()).throw(OSError("no"))
        self.call()
        self.now[0] += gg.STALE_AFTER_S
        self.call()

    def test_run_request_closes_an_idle_session_and_releases_it_on_error(self):
        test = self

        class Client:
            def __init__(self):
                self._api_session, self.fail = test.session, False

            def _run_request(self):
                if self.fail:
                    raise ConnectionError("x")
                return "ok"

        module = types.SimpleNamespace(Client=Client)
        self.assertTrue(gg._install_one_send(module))
        client = Client()
        client.fail = True
        with self.assertRaises(ConnectionError):
            client._run_request()
        self.assertEqual(gg._POOL_USE[id(self.session)][0], 0)
        client.fail = False
        self.now[0] += gg.STALE_AFTER_S
        self.assertEqual(client._run_request(), "ok")
        self.assertEqual(self.closed, 1)


if __name__ == "__main__":
    unittest.main()
