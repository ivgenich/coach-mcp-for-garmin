"""Tests for setup_garmin: the Garmin login the setup page runs, and its limits.

    cd ext && python -m unittest discover -s tests -t tests -p test_setup_garmin.py -v     (standard library only)

Garmin is a fake class: no network, no real account. Every email, password,
code and owner secret is a fake value made at run time; the MFA code is a
random six-digit number that appears nowhere else, so finding it in a log
line means a leak. Clocks are fake and only move forward.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.parse import quote

EXT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # ext/: the modules under test
sys.path.insert(0, EXT)

import auth_store
import garmin_guard
import setup_garmin
import tool_errors
from setup_garmin import GarminLogin


class GarminConnectAuthenticationError(Exception):
    pass


class GarminConnectTooManyRequestsError(Exception):
    pass


class GarminConnectConnectionError(Exception):
    pass


class FakeClock:
    def __init__(self):
        self.now = float(int(time.time()))

    def __call__(self):
        return self.now

    def advance(self, seconds):
        assert seconds >= 0, "fake clocks only move forward"
        self.now += seconds


class FakeClient:
    """garminconnect's Client, as far as the login uses it."""

    def __init__(self, world):
        self.world = world
        self._token_lock = threading.RLock()
        self.is_authenticated = False

    def login(self, email, password, return_on_mfa=False):
        world = self.world
        world.calls.append(("login", email, password, return_on_mfa))
        if world.gate is not None:
            world.started.set()
            world.gate.wait(10)
        if world.login_error is not None:
            raise world.login_error
        if world.mfa:
            return "needs_mfa", {"cookies": [world.state_marker]}
        self.is_authenticated = world.authenticated
        return None, None

    def dump(self, path):
        world = self.world
        world.locks_at_dump.append((self._token_lock._is_owned(), world.refresh_lock.locked()))
        if world.dump_error is not None:
            raise world.dump_error
        os.makedirs(path, exist_ok=True)
        with open(os.path.join(path, garmin_guard.TOKEN_FILE_NAME), "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"token": world.token}))

    def resume_login(self, state, code):
        world = self.world
        world.calls.append(("resume", code))
        world.states.append(state)
        if world.code_errors:
            raise world.code_errors.pop(0)
        self.is_authenticated = world.authenticated
        return None, None


class FakeGarmin:
    def __init__(self, world, email=None, password=None):
        self.world = world
        self.client = FakeClient(world)
        self.username, self.password = email, password  # as garminconnect's Garmin.__init__ keeps them
        world.garmins.append(self)

    def resume_login(self, state, code):
        # garminconnect's Garmin.resume_login: the client's, then the profile load, whose failure propagates
        # after the code was used up. The setup page must not call it.
        self.client.resume_login(state, code)
        raise GarminConnectConnectionError("profile load failed")


class World:
    """What the fake Garmin does next, and what it saw."""

    def __init__(self):
        self.calls = []
        self.states = []
        self.garmins = []
        self.locks_at_dump = []
        self.login_error = None
        self.code_errors = []
        self.dump_error = None
        self.mfa = False
        self.authenticated = True
        self.gate = None
        self.started = threading.Event()
        self.refresh_lock = threading.Lock()
        self.token = "tok_" + secrets.token_hex(8)
        self.state_marker = "state_" + secrets.token_hex(8)

    def make(self, email, password):
        self.calls.append(("make", email, password))
        return FakeGarmin(self, email, password)


class Logs(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def text(self):
        return "\n".join(f"{r.levelname} {r.getMessage()}" for r in self.records)


def secret_forms(value):
    """The spellings a leaked value could take in a log line (scripts/e2e-local.py's approach)."""
    return {value, quote(value, safe=""), json.dumps(value)[1:-1]}


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.tokens = os.path.join(self.tmp, "tokens")
        self.clock = FakeClock()
        self.store = auth_store.AuthStore(os.path.join(self.tmp, "auth.sqlite"), clock=self.clock)
        self.addCleanup(self.store.close)
        self.world = World()
        self.owner_secret = "own_" + secrets.token_urlsafe(32)
        # No digits: a random address held "429" in about 1 run of 680, and classify() read it as a rate limit.
        self.email = "runner-only-in-tests@example.com"
        self.password = "pw_" + secrets.token_urlsafe(12)
        self.code = str(secrets.randbelow(900000) + 100000)
        self.events = []
        self.addCleanup(garmin_guard.supersede_dumps, None)
        self.logs = Logs()
        logger = logging.getLogger("garmin_ext")
        logger.addHandler(self.logs)
        level = logger.level
        logger.setLevel(logging.DEBUG)
        self.addCleanup(logger.setLevel, level)
        self.addCleanup(logger.removeHandler, self.logs)
        self.login = self.make_login()

    def make_login(self, store=None):
        login = GarminLogin(
            attempts=store or self.store,
            token_path=self.tokens,
            make_client=self.world.make,
            is_owner_secret=lambda text: text == self.owner_secret,
            refresh_lock=self.world.refresh_lock,
            on_tokens=lambda: self.events.append("tokens"),
            on_rate_limit=lambda: self.events.append("rate_limit"),
            clock=self.clock,
        )
        self.addCleanup(login.cancel)  # a waiting login's timer thread ends with the test
        return login

    def garmin_calls(self):
        return [call[0] for call in self.world.calls if call[0] != "make"]

    def token_file(self):
        return os.path.join(self.tokens, garmin_guard.TOKEN_FILE_NAME)

    def assert_no_secret_logged(self):
        text = self.logs.text()
        for value in (
            self.email,
            self.password,
            self.code,
            self.owner_secret,
            self.world.state_marker,
            self.world.token,
        ):
            for form in secret_forms(value):
                self.assertNotIn(form, text)


class PasswordStep(Case):
    def test_success_without_mfa_writes_the_tokens(self):
        out = self.login.submit_password("s1", self.email, self.password)
        self.assertEqual((out.kind, out.text), (setup_garmin.DONE, setup_garmin.TEXT_DONE))
        self.assertEqual(
            self.world.calls, [("make", self.email, self.password), ("login", self.email, self.password, True)]
        )
        with open(self.token_file(), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"token": self.world.token})
        self.assertEqual(stat.S_IMODE(os.stat(self.token_file()).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.tokens).st_mode), 0o700)
        self.assertEqual(self.events, ["tokens"])
        # The client's own token lock first, then the refresh lock: both held during the dump.
        self.assertEqual(self.world.locks_at_dump, [(True, True)])
        self.assertFalse(self.world.refresh_lock.locked())
        self.assertIn("INFO setup: Garmin login started", self.logs.text())
        self.assertIn("INFO setup: Garmin login done; tokens written", self.logs.text())
        self.assert_no_secret_logged()

    def test_the_email_is_stripped_and_the_password_is_not(self):
        password = " " + self.password + " "
        self.login.submit_password("s1", f"  {self.email} ", password)
        self.assertEqual(self.world.calls[1], ("login", self.email, password, True))

    def test_a_stale_base64_copy_of_an_older_login_is_deleted(self):
        os.makedirs(self.tokens)
        stale = os.path.join(self.tokens, "garmin_tokens.base64")
        with open(stale, "w", encoding="utf-8") as handle:
            handle.write("old")
        self.login.submit_password("s1", self.email, self.password)
        self.assertFalse(os.path.exists(stale))

    def test_wrong_password_keeps_the_old_tokens(self):
        os.makedirs(self.tokens)
        with open(self.token_file(), "w", encoding="utf-8") as handle:
            handle.write("old tokens")
        self.world.login_error = GarminConnectAuthenticationError(f"bad login for {self.email}")
        out = self.login.submit_password("s1", self.email, self.password)
        self.assertEqual((out.kind, out.text), (setup_garmin.FAILED, setup_garmin.TEXT_WRONG_PASSWORD))
        with open(self.token_file(), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "old tokens")
        self.assertEqual(self.events, [])
        self.assertEqual(self.world.locks_at_dump, [])
        # The exception's text held the email: the log has the class name only.
        self.assertIn(
            "WARNING setup: Garmin login failed (credentials, GarminConnectAuthenticationError)", self.logs.text()
        )
        self.assert_no_secret_logged()

    def test_no_answer_and_other_errors_give_fixed_texts(self):
        for error, text in (
            (GarminConnectConnectionError("boom " + self.email), setup_garmin.TEXT_NO_ANSWER),
            (ConnectionError("x"), setup_garmin.TEXT_NO_ANSWER),
            (TimeoutError("x"), setup_garmin.TEXT_NO_ANSWER),
        ):
            with self.subTest(error=type(error).__name__):
                self.world.login_error = error
                out = self.make_login().submit_password("s1", self.email, self.password)
                self.assertEqual((out.kind, out.text), (setup_garmin.FAILED, text))
                self.clock.advance(1000)
        self.world.login_error = RuntimeError(f"surprise {self.password}")
        out = self.login.submit_password("s1", self.email, self.password)
        self.assertEqual(out.kind, setup_garmin.FAILED)
        self.assertRegex(out.text, r"^The login failed \(ref [0-9a-f]{8}\)\.$")
        self.assertIn(out.text[-10:-2], self.logs.text())
        self.assert_no_secret_logged()

    def test_a_login_that_ends_without_a_session_writes_nothing(self):
        self.world.authenticated = False
        out = self.login.submit_password("s1", self.email, self.password)
        self.assertEqual((out.kind, out.text), (setup_garmin.FAILED, setup_garmin.TEXT_NO_ANSWER))
        self.assertFalse(os.path.exists(self.token_file()))
        self.assertEqual(self.events, [])

    def test_a_failed_write_reports_and_lifts_the_dump_rule(self):
        self.world.dump_error = OSError("disk full")
        out = self.login.submit_password("s1", self.email, self.password)
        self.assertEqual(out.kind, setup_garmin.FAILED)
        self.assertRegex(out.text, r"could not save it \(ref [0-9a-f]{8}\)")
        self.assertEqual(self.events, [])
        self.assertIsNone(garmin_guard._DUMP_OWNER["client"])
        self.assertFalse(self.world.refresh_lock.locked())

    def test_a_failed_write_gives_the_dump_back_to_an_earlier_page_login(self):
        # A first page login wrote its tokens (no restart yet); a second one fails to write: the first
        # client keeps the dump, so the server's old login still cannot write its tokens back.
        self.assertEqual(self.login.submit_password("s1", self.email, self.password).kind, setup_garmin.DONE)
        first = self.world.garmins[0].client
        self.assertIs(garmin_guard._DUMP_OWNER["client"], first)
        self.world.dump_error = OSError("disk full")
        self.assertEqual(self.login.submit_password("s1", self.email, self.password).kind, setup_garmin.FAILED)
        self.assertIs(garmin_guard._DUMP_OWNER["client"], first)

    def test_the_secrets_are_redacted_only_while_the_login_runs(self):
        seen = []
        original = self.world.make

        def make(email, password):
            seen.append(tool_errors.redact(f"{email} {password}"))
            return original(email, password)

        self.world.make = make
        self.login = self.make_login()
        self.login.submit_password("s1", self.email, self.password)
        self.assertEqual(seen, ["<redacted> <redacted>"])
        self.assertNotIn(self.email, tool_errors.registered_secrets())
        self.assertNotIn(self.password, tool_errors.registered_secrets())


class OwnerSecretNeverReachesGarmin(Case):
    def test_refusals_make_no_garmin_call_and_count_nothing(self):
        cases = (
            (self.email, self.owner_secret, setup_garmin.TEXT_OWNER_SECRET),
            ("owner", self.password, setup_garmin.TEXT_OWNER_SECRET),
            (" Owner ", self.password, setup_garmin.TEXT_OWNER_SECRET),
            ("not-an-address", self.password, setup_garmin.TEXT_BAD_INPUT),
            (self.email, "", setup_garmin.TEXT_BAD_INPUT),
            ("a@b\n.example", self.password, setup_garmin.TEXT_BAD_INPUT),
            (self.email, "p" * 257, setup_garmin.TEXT_BAD_INPUT),
        )
        for email, password, text in cases:
            with self.subTest(text=text, email=len(email), password=len(password)):
                out = self.login.submit_password("s1", email, password)
                self.assertEqual((out.kind, out.text), (setup_garmin.REFUSED, text))
        self.assertEqual(self.world.calls, [])
        self.assertEqual(self.store.setup_attempt_times(setup_garmin.KIND_LOGIN, 0), [])
        self.assert_no_secret_logged()


class Mfa(Case):
    def setUp(self):
        super().setUp()
        self.world.mfa = True

    def start(self, session="s1"):
        out = self.login.submit_password(session, self.email, self.password)
        self.assertEqual((out.kind, out.codes_left), (setup_garmin.NEEDS_MFA, 3))
        return out

    def test_code_then_success(self):
        self.start()
        self.assertEqual(self.login.codes_left("s1"), 3)
        self.assertIsNone(self.login.codes_left("s2"))
        # Nothing on disk while the code is awaited: the half-finished login is memory only.
        self.assertFalse(os.path.exists(self.tokens))
        self.assertEqual(sorted(os.listdir(self.tmp)), ["auth.sqlite"])
        out = self.login.submit_code("s1", f" {self.code[:3]} {self.code[3:]} ")
        self.assertEqual(out.kind, setup_garmin.DONE)
        self.assertEqual(self.world.calls[-1], ("resume", self.code))
        self.assertEqual(self.world.states, [{"cookies": [self.world.state_marker]}])  # the same object, in memory
        self.assertTrue(os.path.exists(self.token_file()))
        self.assertIsNone(self.login.codes_left("s1"))
        self.assertEqual(self.events, ["tokens"])
        self.assertIn("INFO setup: Garmin login needs an MFA code", self.logs.text())
        self.assert_no_secret_logged()

    def test_a_failing_profile_load_does_not_lose_an_accepted_code(self):
        # Garmin.resume_login would raise after the client accepted the code; the page calls the client only.
        self.start()
        out = self.login.submit_code("s1", self.code)
        self.assertEqual(out.kind, setup_garmin.DONE)
        self.assertEqual(self.garmin_calls(), ["login", "resume"])
        self.assertTrue(os.path.exists(self.token_file()))
        self.assertEqual(self.events, ["tokens"])

    def test_three_wrong_codes_end_the_login(self):
        self.start()
        self.world.code_errors = [GarminConnectAuthenticationError("Widget MFA failed")] * 3
        first = self.login.submit_code("s1", self.code)
        self.assertEqual(
            (first.kind, first.text, first.codes_left),
            (setup_garmin.NEEDS_MFA, setup_garmin.TEXT_WRONG_CODE.format(left=2), 2),
        )
        second = self.login.submit_code("s1", self.code)
        self.assertEqual(second.codes_left, 1)
        third = self.login.submit_code("s1", self.code)
        self.assertEqual((third.kind, third.text), (setup_garmin.FAILED, setup_garmin.TEXT_NO_TRIES))
        self.assertIsNone(self.login.codes_left("s1"))
        fourth = self.login.submit_code("s1", self.code)
        self.assertEqual((fourth.kind, fourth.text), (setup_garmin.NO_LOGIN, setup_garmin.TEXT_NO_LOGIN))
        self.assertEqual(self.garmin_calls(), ["login", "resume", "resume", "resume"])
        self.assertFalse(os.path.exists(self.token_file()))
        self.assert_no_secret_logged()

    def test_a_code_that_is_not_digits_is_not_sent_or_counted(self):
        self.start()
        for bad in ("", "12ab56", self.owner_secret, "1" * 13, "１２３４５６"):
            out = self.login.submit_code("s1", bad)
            self.assertEqual(
                (out.kind, out.text, out.codes_left), (setup_garmin.NEEDS_MFA, setup_garmin.TEXT_BAD_CODE, 3)
            )
        self.assertEqual(self.garmin_calls(), ["login"])

    def test_the_code_step_ends_after_ten_minutes(self):
        self.start()
        self.clock.advance(setup_garmin.MFA_TTL - 1)
        self.assertEqual(self.login.codes_left("s1"), 3)
        self.clock.advance(1)
        self.login.purge()
        self.assertIsNone(self.login._pending)  # the client object, with Garmin's session cookies, is gone
        out = self.login.submit_code("s1", self.code)
        self.assertEqual(out.kind, setup_garmin.NO_LOGIN)
        self.assertEqual(self.garmin_calls(), ["login"])

    def test_the_waiting_login_keeps_no_email_or_password(self):
        self.start()
        (garmin,) = self.world.garmins
        self.assertEqual((garmin.username, garmin.password), (None, None))
        self.assertIs(self.login._pending.garmin, garmin)
        self.assertEqual(self.login.submit_code("s1", self.code).kind, setup_garmin.DONE)

    def test_a_timer_drops_the_waiting_login_without_another_request(self):
        with mock.patch.object(setup_garmin, "MFA_TTL", 0.05):
            self.start()
        timer = self.login._pending.timer
        self.assertTrue(timer.daemon)
        timer.join(5)
        self.assertIsNone(self.login._pending)  # no purge(), codes_left() or submit ran meanwhile
        self.assertEqual(self.login.submit_code("s1", self.code).kind, setup_garmin.NO_LOGIN)
        self.assertEqual(self.garmin_calls(), ["login"])

    def test_the_timer_ends_with_the_login(self):
        for end in (lambda: self.login.cancel("s1"), lambda: self.login.submit_code("s1", self.code)):
            self.start()
            timer = self.login._pending.timer
            end()
            self.assertIsNone(self.login._pending)
            timer.join(5)
            self.assertFalse(timer.is_alive())

    def test_cancel_drops_only_the_sessions_own_login(self):
        self.start()
        self.assertFalse(self.login.cancel("s2"))
        self.assertEqual(self.login.codes_left("s1"), 3)
        self.assertTrue(self.login.cancel("s1"))
        self.assertIsNone(self.login._pending)
        self.assertEqual(self.login.submit_code("s1", self.code).kind, setup_garmin.NO_LOGIN)
        self.start()
        self.assertTrue(self.login.cancel())  # sign out everywhere
        self.assertIsNone(self.login._pending)

    def test_another_session_cannot_take_over_or_replace_a_waiting_login(self):
        self.start("s1")
        out = self.login.submit_password("s2", self.email, self.password)
        self.assertEqual((out.kind, out.text), (setup_garmin.BUSY, setup_garmin.TEXT_BUSY_OTHER))
        self.assertEqual(self.login.submit_code("s2", self.code).kind, setup_garmin.NO_LOGIN)
        self.assertEqual(self.garmin_calls(), ["login"])
        self.assertEqual(self.login.codes_left("s1"), 3)

    def test_a_rate_limit_at_the_code_closes_the_page(self):
        self.start()
        self.world.code_errors = [GarminConnectTooManyRequestsError("429")]
        out = self.login.submit_code("s1", self.code)
        self.assertEqual(out.kind, setup_garmin.CLOSED)
        self.assertIsNone(self.login._pending)
        self.assertEqual(self.events, ["rate_limit"])

    def test_no_answer_at_the_code_keeps_the_login_and_counts_a_try(self):
        self.start()
        self.world.code_errors = [GarminConnectConnectionError("timeout")]
        out = self.login.submit_code("s1", self.code)
        self.assertEqual((out.kind, out.text, out.codes_left), (setup_garmin.NEEDS_MFA, setup_garmin.TEXT_NO_ANSWER, 2))
        self.assertEqual(self.login.submit_code("s1", self.code).kind, setup_garmin.DONE)


class OneAtATime(Case):
    def test_a_second_submit_is_busy_until_the_first_thread_ends(self):
        self.world.gate = threading.Event()
        results = []
        thread = threading.Thread(
            target=lambda: results.append(self.login.submit_password("s1", self.email, self.password))
        )
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(self.world.gate.set)
        self.assertTrue(self.world.started.wait(10))
        self.assertTrue(self.login.running())
        # Whoever asks while the first Garmin call is still out gets "busy", with no second Garmin call: the
        # lock belongs to the thread, not to a request that may have given up.
        second = self.login.submit_password("s2", self.email, self.password)
        self.assertEqual((second.kind, second.text), (setup_garmin.BUSY, setup_garmin.TEXT_BUSY))
        self.assertEqual(self.login.submit_code("s1", self.code).kind, setup_garmin.BUSY)
        self.assertEqual(self.garmin_calls(), ["login"])
        self.world.gate.set()
        thread.join(10)
        self.assertFalse(self.login.running())
        self.assertEqual(results[0].kind, setup_garmin.DONE)
        self.assertEqual(self.login.last_outcome().kind, setup_garmin.DONE)
        # One attempt was counted, not two.
        self.assertEqual(len(self.store.setup_attempt_times(setup_garmin.KIND_LOGIN, 0)), 1)


class Caps(Case):
    def fail(self, login=None):
        self.world.login_error = GarminConnectAuthenticationError("no")
        return (login or self.login).submit_password("s1", self.email, self.password)

    def test_three_submits_per_15_minutes(self):
        for _ in range(3):
            self.assertEqual(self.fail().kind, setup_garmin.FAILED)
            self.clock.advance(60)
        out = self.fail()
        self.assertEqual(out.kind, setup_garmin.CAPPED)
        self.assertEqual(out.until, self.clock.now - 180 + 900)
        self.assertIn(setup_garmin.when_text(out.until), out.text)
        self.assertEqual(self.garmin_calls(), ["login"] * 3)
        self.clock.advance(900 - 180)
        self.assertEqual(self.fail().kind, setup_garmin.FAILED)

    def test_six_submits_per_24_hours(self):
        for _ in range(6):
            self.assertEqual(self.fail().kind, setup_garmin.FAILED)
            self.clock.advance(1000)
        out = self.fail()
        self.assertEqual(out.kind, setup_garmin.CAPPED)
        self.assertEqual(out.until, self.clock.now - 6000 + 86400)
        self.assertEqual(self.garmin_calls(), ["login"] * 6)

    def test_the_cap_survives_a_restart(self):
        for _ in range(3):
            self.fail()
        again = auth_store.AuthStore(self.store.path, clock=self.clock)
        self.addCleanup(again.close)
        self.assertEqual(self.fail(self.make_login(again)).kind, setup_garmin.CAPPED)
        self.assertEqual(self.garmin_calls(), ["login"] * 3)

    def test_a_rate_limit_closes_the_page_for_an_hour_then_a_day(self):
        self.world.login_error = GarminConnectTooManyRequestsError("All login strategies rate limited")
        out = self.login.submit_password("s1", self.email, self.password)
        self.assertEqual(out.kind, setup_garmin.CLOSED)
        self.assertEqual(out.until, self.clock.now + 3600)
        self.assertIn(setup_garmin.when_text(out.until), out.text)
        self.assertEqual(self.events, ["rate_limit"])
        self.assertIn("WARNING setup: Garmin rate limit; page logins closed until", self.logs.text())
        # Closed: no Garmin call, also after a restart (another store on the same file).
        again = auth_store.AuthStore(self.store.path, clock=self.clock)
        self.addCleanup(again.close)
        self.world.login_error = None
        self.clock.advance(3599)
        closed = self.make_login(again).submit_password("s1", self.email, self.password)
        self.assertEqual((closed.kind, closed.until), (setup_garmin.CLOSED, out.until))
        self.assertEqual(self.garmin_calls(), ["login"])
        self.clock.advance(1)
        self.assertIsNone(self.login.closed_until())
        # A second rate limit within 24 hours: a day.
        self.world.login_error = GarminConnectTooManyRequestsError("again")
        second = self.login.submit_password("s1", self.email, self.password)
        self.assertEqual((second.kind, second.until), (setup_garmin.CLOSED, self.clock.now + 86400))

    def test_a_connection_error_that_names_a_429_counts_as_a_rate_limit(self):
        self.world.login_error = GarminConnectConnectionError("All login strategies exhausted: HTTP 429")
        self.assertEqual(self.login.submit_password("s1", self.email, self.password).kind, setup_garmin.CLOSED)

    def test_classify(self):
        class Sub(GarminConnectTooManyRequestsError):
            pass

        class ReadTimeout(Exception):
            pass

        for error, group in (
            (Sub("x"), "rate_limited"),
            (GarminConnectAuthenticationError("x"), "credentials"),
            (GarminConnectConnectionError("x"), "no_answer"),
            (ReadTimeout(), "no_answer"),
            (OSError("x"), "no_answer"),
            (ValueError("429"), "other"),
            (KeyError("x"), "other"),
        ):
            self.assertEqual(setup_garmin.classify(error), group, type(error).__name__)


class Classify(unittest.TestCase):
    def test_a_429_counts_only_as_a_number_of_its_own(self):
        for text, group in (
            ("GarminConnectTooManyRequestsError: Mobile login returned 429 - rate limited", "rate_limited"),
            ("All login strategies exhausted: X: Portal: 429 in JSON body", "rate_limited"),
            ("Portal (HTTP 429/427).", "rate_limited"),
            ("HTTP Error 429: ", "rate_limited"),
            ("429 Client Error: Too Many Requests for url: https://sso.example.com/", "rate_limited"),
            ("boom runner-1a429b7c@example.com", "no_answer"),
            ("read timed out after 14290 ms", "no_answer"),
            ("request 84291 failed: HTTP 503", "no_answer"),
        ):
            with self.subTest(text=text):
                self.assertEqual(setup_garmin.classify(GarminConnectConnectionError(text)), group)


class TokenState(Case):
    def test_tokens_present_is_entrypoints_rule(self):
        self.assertFalse(setup_garmin.tokens_present(self.tokens))
        os.makedirs(self.tokens)
        self.assertFalse(setup_garmin.tokens_present(self.tokens))
        self.assertIsNone(setup_garmin.token_time(self.tokens))
        with open(self.token_file(), "w", encoding="utf-8") as handle:
            handle.write("{}")
        self.assertTrue(setup_garmin.tokens_present(self.tokens))
        self.assertEqual(setup_garmin.token_time(self.tokens), os.stat(self.token_file()).st_mtime)

    def test_when_text(self):
        self.assertEqual(setup_garmin.when_text(1796083200.0), "00:00 UTC on 1 December")


class SupersededDump(unittest.TestCase):
    """garmin_guard's dump wrapper refuses the old client once the page wrote a new login."""

    def setUp(self):
        self.addCleanup(garmin_guard.supersede_dumps, None)

    def test_only_the_new_client_may_write(self):
        new, old = object(), object()
        self.assertFalse(garmin_guard._superseded(old))
        garmin_guard.supersede_dumps(new)
        self.assertFalse(garmin_guard._superseded(new))
        with self.assertLogs("garmin_ext.guard", "WARNING") as logs:
            self.assertTrue(garmin_guard._superseded(old))
        self.assertEqual(len(logs.output), 1)
        with mock.patch.object(garmin_guard.log, "warning") as warning:
            self.assertTrue(garmin_guard._superseded(old))  # one line, not one per refresh
        warning.assert_not_called()
        self.assertIs(garmin_guard.supersede_dumps(None), new)  # the previous owner, to put back
        self.assertFalse(garmin_guard._superseded(old))
        self.assertIsNone(garmin_guard.supersede_dumps(None))


if __name__ == "__main__":
    unittest.main()
