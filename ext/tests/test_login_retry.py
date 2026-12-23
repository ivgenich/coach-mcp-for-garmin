"""The Garmin login at the start is tried again when Garmin did not answer (login_retry.py): upstream's own init_api
and pending client and the real garminconnect, over a stand-in for Garmin that counts every request. No network."""

import base64
import contextlib
import importlib.util
import io
import json
import os
import queue
import re
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

import garmin_guard as gg
import garmin_notices
import login_retry as lr
import setup_garmin
import tool_errors as te

from test_garmin_library import Response, keep_hooks
from test_launch_support import HAVE_UPSTREAM, keep_own_attr, quiet, without_wrappers

HAVE_GARMINCONNECT = importlib.util.find_spec("garminconnect") is not None
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DOWN, BUSY, REFUSED, OK = "down", 429, 401, "ok"


def token(seconds):
    """A token that expires in `seconds` (the library reads only its payload)."""
    parts = ({"alg": "RS256"}, {"exp": time.time() + seconds, "client_id": "C"})
    return ".".join(base64.urlsafe_b64encode(json.dumps(p).encode()).decode().rstrip("=") for p in parts) + ".x"


class FakeGarmin:
    """What Garmin answers now: `api` and `auth` are DOWN, an HTTP status or OK. `sent` names each request."""

    def __init__(self):
        self.api = self.auth = OK
        self.sent = []

    def request(self, method, url, **kwargs):
        name = "refresh" if "diauth" in url else url.rsplit("/", 1)[-1]
        self.sent.append(name)
        state = self.auth if name == "refresh" else self.api
        if state == DOWN:
            import requests

            raise requests.ConnectionError("no route (object at 0x401429)")  # digits that mean nothing
        if state != OK:
            return Response(state, {"message": "no"})
        return Response(
            200,
            {
                "refresh": {"access_token": token(86400), "refresh_token": "r2"},
                "socialProfile": {"displayName": "tester", "fullName": "T", "profileId": 7},
                "user-settings": {"userData": {"measurementSystem": "metric"}},
            }.get(name, {}),
        )

    def take(self):
        sent, self.sent = self.sent, []
        return sent


@unittest.skipUnless(HAVE_UPSTREAM and HAVE_GARMINCONNECT, "needs upstream garmin_mcp and garminconnect")
class Retry(unittest.TestCase):
    def setUp(self):
        import mcp2_compat

        mcp2_compat.install()
        import garmin_mcp
        from garmin_mcp import courses, token_utils
        from garminconnect.client import Client

        quiet(self, "garminconnect", "garmin_ext")
        keep_hooks(self)
        without_wrappers(self, Client, "_di_token_post")
        for module, name in ((garmin_mcp, "init_api"), (token_utils, "describe_token_failure")):
            keep_own_attr(self, module, name)
            setattr(module, name, getattr(getattr(module, name), "__wrapped__", getattr(module, name)))
        keep_own_attr(self, courses, "garmin_client")
        self.addCleanup(te.use_start_text, False)
        self.garmin, self.guard = FakeGarmin(), gg.GarminGuard()
        init = Client.__init__

        def __init__(client, *args, **kwargs):
            init(client, *args, **kwargs)
            client._api_session = types.SimpleNamespace(request=self.garmin.request, close=lambda: None)

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = os.path.realpath(folder.name)
        self.slept, self.gate = queue.Queue(), threading.Semaphore(0)

        def sleep(seconds):
            self.slept.put(seconds)
            self.gate.acquire()

        for patcher in (
            mock.patch.object(Client, "__init__", __init__),
            mock.patch.object(Client, "_http_post", lambda client, url, **k: self.garmin.request("POST", url)),
            mock.patch.object(lr, "_sleep", sleep),
            mock.patch.object(lr, "JITTER", 0),
            mock.patch.dict(os.environ, {"GARMINTOKENS": self.folder}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        gg.install_no_retries()
        gg.install_atomic_token_dump()
        lr.install(lambda: self.guard)
        lr.install(lambda: self.guard)  # twice is once
        self.upstream, self.courses = garmin_mcp, courses

    def store(self, seconds=86400):
        with open(os.path.join(self.folder, "garmin_tokens.json"), "w", encoding="utf-8") as f:
            json.dump({"di_token": token(seconds), "di_refresh_token": "r1", "di_client_id": "C"}, f)

    def start(self, password=None):
        """Upstream's own start: the login in the background, every tool behind the pending client."""
        email = "someone@example.invalid" if password else None
        self.err = io.StringIO()
        redirect = contextlib.redirect_stderr(self.err)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)
        pending = self.upstream._PendingGarminClient(30)
        self.courses.garmin_client = self.upstream._GarminProxy(pending, timeout=10)
        pending.start(lambda: self.upstream.init_api(email, password))
        self.assertTrue(pending._ready.wait(20))

    def pause(self):
        """The pause the retry waits in now."""
        return self.slept.get(timeout=20)

    def wake(self):
        self.gate.release()

    def ended(self):
        deadline = time.monotonic() + 20
        while lr.retrying() and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertFalse(lr.retrying())

    def tool(self):
        """(group, client text) of a tool call that fails."""
        with self.assertRaises(Exception) as cm:
            self.courses.garmin_client.get_devices()
        group = te.classify_exception(cm.exception)[0]
        self.assertEqual(te.classify_text(f"Error retrieving devices: {cm.exception}")[0], group)
        return group, te.client_text(group)

    def readyz(self):
        original = self.upstream._readiness
        try:
            garmin_notices.install_readyz(garmin_notices.Outcomes, retrying=lr.retrying)
            return self.upstream._readiness(self.courses.garmin_client._client)
        finally:
            self.upstream._readiness = original

    def test_a_garmin_that_is_down_and_comes_back(self):
        import feature_startup

        self.store()
        self.garmin.api = DOWN
        self.start()
        for want in (30, 60, 120, 240, 480, 900, 900):
            self.assertEqual(self.pause(), want)
            self.assertEqual(self.garmin.take(), ["socialProfile"], "one request a try")
            group, text = self.tool()
            self.assertEqual(group, te.UNAVAILABLE)
            self.assertIn("did not answer when this server started", text)
            self.assertIn("keeps trying by itself", text)
            self.assertEqual(self.garmin.take(), [], "a tool call sends nothing and starts no try")
            self.assertEqual(lr.login_state(), "retrying")
            self.assertEqual(self.readyz(), (503, {"status": "failed", "garmin_login": "retrying"}))
            self.assertIsNone(feature_startup.app_garmin_client())
            self.wake()
        self.pause()
        self.garmin.take()
        self.garmin.api = OK
        self.wake()
        self.ended()
        self.assertEqual(self.garmin.take(), ["socialProfile", "user-settings"])
        self.assertEqual(self.readyz(), (200, {"status": "ready"}))
        self.assertEqual(self.courses.garmin_client.get_devices(), {})
        self.assertIsNotNone(feature_startup.app_garmin_client())
        self.assertNotIn("when this server started", te.client_text(te.UNAVAILABLE))
        self.assertFalse(self.guard.outcomes().failing)
        self.assertNotIn("garmin-mcp-auth", self.err.getvalue(), "nobody is sent to log in again")

    def test_a_rate_limit_waits_long_and_no_try_goes_out_while_the_guard_blocks(self):
        self.store()
        self.garmin.api = BUSY
        self.start()
        self.assertEqual(self.pause(), 900)
        self.assertEqual(self.garmin.take(), ["socialProfile"])
        with self.assertRaises(gg.GuardBlocked) as cm:  # what a tool call meets first: the rate-limit text
            self.guard.before_call(gg.TOOL)
        self.assertEqual(cm.exception.group, te.RATE_LIMITED)
        self.assertEqual(self.tool()[0], te.UNAVAILABLE, "never read as a new rate limit, which would extend the block")
        self.wake()  # early: the guard still blocks
        held = self.pause()
        self.assertTrue(800 < held <= 900, held)
        self.assertEqual(self.garmin.take(), [])
        for want in (1800, 3600, 3600):
            self.guard._memory._cooldowns.clear()  # the block is over
            self.wake()
            self.assertEqual(self.pause(), want)
            self.assertEqual(self.garmin.take(), ["socialProfile"])
        self.guard._memory._cooldowns.clear()
        self.garmin.api = OK
        self.wake()
        self.ended()
        self.assertEqual(lr.login_state(), "ready")

    def test_a_refused_login_is_never_tried_again(self):
        for status in (401, 403):
            with self.subTest(status):
                self.store()
                self.garmin.api = self.garmin.auth = status
                self.start()
                self.assertFalse(lr.retrying())
                self.assertEqual(self.garmin.take(), ["socialProfile", "refresh"][: 2 if status == 401 else 1])
                self.assertEqual(self.tool()[0], te.LOGIN)
                self.assertEqual(self.readyz(), (503, {"status": "failed"}))
                self.assertIn("garmin-mcp-auth", self.err.getvalue())

    def test_no_login_sends_nothing(self):
        self.start()
        self.assertFalse(lr.retrying())
        self.assertEqual((self.garmin.take(), self.tool()[0]), ([], te.LOGIN))

    def test_a_login_refused_at_a_later_try_ends_the_retry_without_the_password(self):
        self.store()
        self.garmin.api = DOWN
        self.start(password="not-a-real-one")
        self.pause()
        self.assertEqual(self.garmin.take(), ["socialProfile"], "no password login because Garmin is down")
        self.garmin.api = self.garmin.auth = REFUSED
        self.wake()
        self.ended()
        self.assertEqual(self.garmin.take(), ["socialProfile", "refresh"])
        self.assertEqual((self.tool()[0], lr.login_state()), (te.LOGIN, "failed"))

    def test_an_expired_token_is_renewed_once_the_sign_in_service_answers(self):
        """The usual start: the access token is old. The refresh fails, the old token gets a 401: no refused login."""
        self.store(seconds=-60)
        self.garmin.auth, self.garmin.api = 503, 401
        self.start()
        for _ in range(2):
            self.pause()
            self.assertEqual(self.garmin.take(), ["refresh", "socialProfile"], "one refresh a try, not three")
            self.wake()
        self.pause()
        self.garmin.take()
        self.garmin.auth = self.garmin.api = OK
        self.wake()
        self.ended()
        self.assertEqual(self.garmin.take(), ["refresh", "socialProfile", "user-settings"])
        with open(os.path.join(self.folder, "garmin_tokens.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["di_refresh_token"], "r2")

    def test_a_token_another_process_renewed_is_taken_over(self):
        self.store(seconds=-60)
        self.garmin.auth = self.garmin.api = DOWN
        self.start()
        self.pause()
        self.garmin.take()
        self.store()
        self.garmin.auth = self.garmin.api = OK
        self.wake()
        self.ended()
        self.assertEqual(self.garmin.take(), ["socialProfile", "user-settings"], "no second refresh")

    def test_the_retry_ends_when_the_setup_page_has_a_new_login(self):
        self.store()
        self.garmin.api = DOWN
        self.start()
        self.pause()
        self.garmin.take()
        self.garmin.api = OK
        self.addCleanup(gg.supersede_dumps, gg.supersede_dumps(object()))
        self.wake()
        self.ended()
        self.assertEqual((self.garmin.take(), self.tool()[0]), ([], te.LOGIN))

    def test_check_finds_a_moved_hook(self):
        from garminconnect.client import Client

        lr.check()
        with mock.patch.object(Client, "_di_token_post", None), self.assertRaisesRegex(RuntimeError, "login_retry"):
            lr.check()
        with mock.patch.object(self.upstream, "init_api", without_the_hook), self.assertRaises(RuntimeError):
            lr.check()


def without_the_hook(email, password):
    """An init_api that explains a failure in another place."""


without_the_hook.__module__ = "garmin_mcp"


class Pure(unittest.TestCase):
    """No upstream, no library."""

    def test_the_status_decides_and_words_do_not(self):
        def failed(name, status=None, cause=None):
            error = type(name, (Exception,), {})("401 429 unauthorized")
            if status is not None:
                error.response = types.SimpleNamespace(status_code=status)
            error.__cause__ = cause
            return error

        auth, conn, many = (f"GarminConnect{n}Error" for n in ("Authentication", "Connection", "TooManyRequests"))
        for error, refresh, want in (
            (failed(auth), None, lr.REFUSED),  # no token file
            (failed(auth, 401), None, lr.REFUSED),
            (failed(auth, 401), lr.REFUSED, lr.REFUSED),
            (failed(auth, 401), lr.UNREACHABLE, lr.UNREACHABLE),
            (failed(auth, 401), lr.RATE_LIMITED, lr.RATE_LIMITED),
            (failed(auth, 403), lr.UNREACHABLE, lr.REFUSED),
            (failed(auth, cause=ConnectionError("x")), None, lr.UNREACHABLE),  # the library read "401" in an address
            (failed(many, cause=ConnectionError("x")), None, lr.UNREACHABLE),
            (failed(many), None, lr.RATE_LIMITED),
            (failed(conn, 427), None, lr.RATE_LIMITED),
            (failed(conn, 502), None, lr.UNREACHABLE),
            (failed(conn), None, lr.UNREACHABLE),
            (FileNotFoundError("x"), None, lr.REFUSED),
        ):
            with self.subTest(f"{type(error).__name__} {getattr(error, 'response', None)} {refresh}"):
                self.assertEqual(lr.kind_of(error, refresh), want)

    def test_a_pause_is_up_to_a_fifth_longer(self):
        for _ in range(50):
            self.assertTrue(30 <= next(lr._pauses(lr.UNREACHABLE)) <= 36)

    def test_a_report_ends_at_its_first_call(self):
        import status_common

        self.assertTrue(any(marker in str(lr.NotReached()).lower() for marker in status_common.base._SYSTEMIC_MARKERS))

    def test_the_client_texts(self):
        self.addCleanup(te.use_start_text, False)
        self.addCleanup(te.use_local_texts, te._LOCAL["on"])
        te.use_start_text(True)
        text = te.client_text(te.UNAVAILABLE)
        self.assertTrue(text.startswith("Error: Garmin Connect did not answer"))
        self.assertTrue(text.isascii() and len(text) <= 300)
        self.assertEqual(te.classify_text(text)[0], te.UNAVAILABLE)
        # The local install's login text gives the command docs/local-install.md gives.
        te.use_local_texts(True)
        with open(os.path.join(ROOT, "docs", "local-install.md"), encoding="utf-8") as f:
            command = next(line.strip() for line in f if line.startswith("uvx ") and "coach-garmin-login" in line)
        pin = r"@v\d+\.\d+\.\d+ "  # the release check keeps the two versions equal
        self.assertTrue(re.sub(pin, "@v ", te.client_text(te.LOGIN)).endswith(re.sub(pin, "@v ", command)))

    def test_the_setup_pages_line(self):
        self.assertEqual(setup_garmin.login_status(True, "ready"), ("ok", "Garmin is connected."))
        self.assertIn("need not log in again", setup_garmin.login_status(True, "retrying")[1])
        self.assertIn("Log in again below", setup_garmin.login_status(True, "failed")[1])
        self.assertIn("still starting", setup_garmin.login_status(True, "pending")[1])
        self.assertIn("not connected yet", setup_garmin.login_status(False, "retrying")[1])


if __name__ == "__main__":
    unittest.main()
