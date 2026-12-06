"""What this repository relies on in the INSTALLED garminconnect (the full test leg; the image pins 0.3.21).

    cd ext && python -m unittest discover -s tests -t tests -p test_garmin_library.py

Every test here builds a real garminconnect.Garmin whose HTTP session is a recorder with scripted answers, and
refuses any socket: nothing reaches Garmin. They pin the points where a garminconnect upgrade can change this
server without a failing import: the hooks ext/ puts on the library (the request path guard, the token refresh
lock and its lock order, the token file write, the retry switch), the exceptions the library raises for each
HTTP status and the group tool_errors gives them, the paths it builds (percent-encoded display names, queries
as params=) and the extra profile request behind "today". The stand-in classes of test_garmin_guard.py and
test_launch_paths.py cover the same hooks without the library (the stdlib leg).
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import socket
import stat
import sys
import tempfile
import threading
import unittest
from unittest import mock

import garmin_guard as gg
import garmin_paths
import tool_errors

from test_launch_support import fake_secret, quiet, without_wrappers

HAVE_GARMINCONNECT = importlib.util.find_spec("garminconnect") is not None
NEEDS = "needs garminconnect"


class Response:
    """A requests.Response stand-in: a status and a JSON body."""

    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = {} if body is None else body
        self.content = json.dumps(self._body).encode()
        self.text = self.content.decode()
        self.ok = status < 400

    def json(self):
        return self._body


class Session:
    """Records every request and answers from `script` (a list used in order, then 200 {}); an item that is an
    exception is raised."""

    def __init__(self):
        self.sent = []
        self.headers = []  # each request's headers, in the order of `sent`
        self.script = []

    def request(self, method, url, headers=None, **kwargs):
        self.sent.append((method, url, kwargs))
        self.headers.append(dict(headers or {}))
        answer = self.script.pop(0) if self.script else Response()
        if isinstance(answer, BaseException):
            raise answer
        return answer


def keep_hooks(test):
    """The library as it is installed, for this test only: the hooks an earlier test left on garminconnect's
    Client and Garmin (they are set on the classes, for the whole process) are taken off now, and whatever
    was there, plus anything this test installs, is put back or removed when it ends."""
    import garminconnect
    from garminconnect.client import Client

    for name in ("_run_request", "_refresh_session", "dump"):
        without_wrappers(test, Client, name)
    without_wrappers(test, garminconnect.Garmin, "__init__")
    for name in gg.PROFILE_LOADERS:  # install_no_retries() bounds the profile loads too
        if hasattr(garminconnect.Garmin, name):
            without_wrappers(test, garminconnect.Garmin, name)
    try:
        from garminconnect.api import base
    except ImportError:
        base = None
    if base is not None and hasattr(base, "_profile_fetch_error"):
        patcher = mock.patch.object(
            base, "_profile_fetch_error", getattr(base._profile_fetch_error, "__wrapped__", base._profile_fetch_error)
        )
        patcher.start()
        test.addCleanup(patcher.stop)
    warned = dict(gg._NAME_WARNED)
    gg._NAME_WARNED["done"] = False
    test.addCleanup(lambda: gg._NAME_WARNED.update(warned))
    saved = dict(gg._INSTALLED_REFRESH)
    test.addCleanup(lambda: (gg._INSTALLED_REFRESH.clear(), gg._INSTALLED_REFRESH.update(saved)))


def real_garmin(test, display_name="MyName"):
    """(a logged-in looking garminconnect.Garmin, its recording Session). No network: a socket fails the test."""
    import garminconnect
    from garminconnect.client import Client

    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to reach the network")

    session = Session()
    patchers = [mock.patch.object(socket.socket, "connect", refuse), mock.patch.object(socket, "getaddrinfo", refuse)]
    if hasattr(Client, "_fresh_api_session"):  # garminconnect 0.3.2: a new session for every call
        patchers.append(mock.patch.object(Client, "_fresh_api_session", lambda client: session))
    for patcher in patchers:
        patcher.start()
        test.addCleanup(patcher.stop)
    garmin = garminconnect.Garmin()
    garmin.client._api_session = session  # 0.3.3 and later: one session per client
    garmin.client.di_token = fake_secret(24)  # not a JWT: never "expires soon", so no refresh is tried
    garmin.display_name, garmin.unit_system = display_name, "metric"
    return garmin, session


@unittest.skipUnless(HAVE_GARMINCONNECT, NEEDS)
class Hooks(unittest.TestCase):
    """The hooks find their methods on the installed library's class layout, and stack in either order."""

    def setUp(self):
        keep_hooks(self)
        quiet(self, "garminconnect", "garmin_ext")

    def test_the_build_check_passes_and_names_what_it_wraps(self):
        from garminconnect.client import Client

        garmin_paths.check_path_guard_hook()
        hook = garmin_paths.client_attr(Client, "_run_request")
        self.assertTrue(callable(hook))
        for name in (
            "connectapi",
            "download",
            "request",
            "post",
            "put",
            "delete",
            "dump",
            "dumps",
            "loads",
            "_refresh_session",
            "_token_expires_soon",
        ):
            with self.subTest(name=name):
                self.assertTrue(callable(garmin_paths.client_attr(Client, name)))
        with self.assertRaises(KeyError):
            garmin_paths.client_attr(Client, "_no_such_method")

    def test_the_checks_pass_with_every_hook_installed(self):
        garmin_paths.install_path_guard()
        gg.install_no_retries()
        gg.install_refresh_lock(threading.Lock())
        garmin_paths.check_path_guard_hook()
        gg.check_retry_hooks()

    def test_a_new_function_that_reaches_the_session_fails_the_build_check(self):
        """G2: what a later release could bring, a method that sends without Client._run_request."""
        from garminconnect.client import Client, transport

        def stream(self, path, **kwargs):
            return self._api_session.request("GET", f"{self._connectapi}/{path.lstrip('/')}", **kwargs)

        def fast_delete(self, path):
            session = self.client.cs
            return session.request("DELETE", "https://connectapi.garmin.com/" + path)

        def harmless(self, path):
            return self.client.request("GET", "connectapi", path)  # the library's own guarded API

        import garminconnect

        for owner, function, uses in (
            (transport.ApiTransportMixin, stream, "self._api_session.request"),
            (Client, stream, "self._api_session.request"),
            (garminconnect.Garmin, fast_delete, "session.request"),
        ):
            function.__module__ = transport.__name__  # as if the library shipped it
            with mock.patch.object(owner, function.__name__, function, create=True):
                with self.subTest(owner=owner.__name__), self.assertRaises(RuntimeError) as cm:
                    garmin_paths.check_path_guard_hook()
                self.assertIn(f"{function.__name__} uses {uses}", str(cm.exception))
                with self.assertRaises(RuntimeError):
                    garmin_paths.install_path_guard()
        harmless.__module__ = transport.__name__
        with mock.patch.object(garminconnect.Garmin, "harmless", harmless, create=True):
            garmin_paths.check_path_guard_hook()
        garmin_paths.check_path_guard_hook()

    def test_the_retry_check_fails_when_a_loop_moves(self):
        from garminconnect.api import base
        import garminconnect

        gg.check_retry_hooks()
        with (
            mock.patch.object(base, "_profile_fetch_error", lambda exc, what: None),
            self.assertRaisesRegex(RuntimeError, "garminconnect changed where it retries"),
        ):
            gg.check_retry_hooks()
        with (
            mock.patch.object(garminconnect.Garmin, "_load_social_profile", lambda self: None),
            self.assertRaisesRegex(RuntimeError, "_load_social_profile"),
        ):
            gg.check_retry_hooks()

    def test_the_guard_is_set_on_client_itself_once(self):
        from garminconnect.client import Client

        garmin_paths.install_path_guard()
        guarded = vars(Client)["_run_request"]  # on Client, whichever class defines the original
        self.assertTrue(garmin_paths.path_guard_installed(guarded))
        garmin_paths.install_path_guard()
        self.assertIs(vars(Client)["_run_request"], guarded)
        garmin_paths.check_path_guard_hook()  # still passes with the guard on

    def test_guard_and_tracing_stack_in_either_order(self):
        from garminconnect.client import Client
        from test_launch_support import load_launch, Stubs

        launch = load_launch(self, Stubs().modules)
        for first, second in (
            (launch._install_path_guard, launch._trace_garmin_requests),
            (launch._trace_garmin_requests, launch._install_path_guard),
        ):
            with self.subTest(first=first.__name__):
                without_wrappers(self, Client, "_run_request")
                first()
                second()
                first()
                second()
                wrappers = []
                fn = vars(Client)["_run_request"]
                while getattr(fn, "__wrapped__", None) is not None:
                    wrappers.append(
                        "guard"
                        if getattr(fn, "_coach_path_guard", False)
                        else "trace"
                        if getattr(fn, "_coach_traced", False)
                        else "other"
                    )
                    fn = fn.__wrapped__
                self.assertEqual(sorted(wrappers), ["guard", "trace"])
                garmin_paths.check_path_guard_hook()
                garmin, session = real_garmin(self)
                with self.assertRaises(garmin_paths.GarminPathRefused):
                    garmin.client.connectapi("a/../b")
                self.assertEqual(session.sent, [])

    def test_every_api_method_goes_through_the_guard(self):
        garmin_paths.install_path_guard()
        garmin, session = real_garmin(self)
        client = garmin.client
        for call in (
            lambda p: client.connectapi(p),
            lambda p: client.download(p),
            lambda p: client.request("GET", "connectapi", p),
            lambda p: client.post("connectapi", p, json={}),
            lambda p: client.put("connectapi", p, json={}),
            lambda p: client.delete("connectapi", p),
        ):
            with self.assertRaises(garmin_paths.GarminPathRefused):
                call("a/../b")
        # A write is refused by the method allowlist even on a plain path (PLAN_WRITES is off here).
        with self.assertRaises(garmin_paths.GarminMethodRefused):
            client.post("connectapi", "/workout-service/workout", json={})
        self.assertEqual(session.sent, [])
        client.connectapi("/course-service/course/1")
        self.assertEqual(
            [(m, u.split("garmin.com", 1)[1]) for m, u, _ in session.sent], [("GET", "/course-service/course/1")]
        )


@unittest.skipUnless(HAVE_GARMINCONNECT, NEEDS)
class NoRetries(unittest.TestCase):
    """install_no_retries(): one Garmin request per call, as with garminconnect 0.3.2."""

    def setUp(self):
        keep_hooks(self)
        quiet(self, "garminconnect", "garmin_ext")

    def test_every_new_client_sends_each_call_once(self):
        import garminconnect
        import requests

        self.assertTrue(gg.install_no_retries())
        self.assertTrue(gg.install_no_retries())  # twice: one wrapper
        self.assertFalse(hasattr(garminconnect.Garmin.__init__.__wrapped__, "_coach_no_retries"))
        self.assertEqual(garminconnect.Garmin().retry_attempts, 0)
        if "retry_attempts" in garminconnect.Garmin.__init__.__wrapped__.__code__.co_varnames:
            self.assertEqual(garminconnect.Garmin(retry_attempts=3).retry_attempts, 0)  # whatever the caller asks
        for failure in (Response(503), Response(500), requests.ConnectionError("reset"), requests.Timeout("slow")):
            garmin, session = real_garmin(self)
            session.script = [failure, Response(200, {"late": True})]
            with (
                self.subTest(failure=type(failure).__name__),
                self.assertRaises(garminconnect.GarminConnectConnectionError) as cm,
            ):
                garmin.connectapi("/course-service/course/1")
            self.assertEqual(len(session.sent), 1)
            self.assertEqual(tool_errors.classify_exception(cm.exception)[0], tool_errors.UNAVAILABLE)

    def tokens(self):
        folder = tempfile.mkdtemp(prefix="garmin-library-test-")
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        with open(os.path.join(folder, "garmin_tokens.json"), "w", encoding="utf-8") as f:
            json.dump({"di_token": fake_secret(24), "di_refresh_token": fake_secret(24), "di_client_id": "c"}, f)
        return folder

    def unnamed(self, script):
        garmin, session = real_garmin(self, display_name=None)
        session.script = list(script)
        return garmin, session

    def test_a_rejected_token_is_not_sent_twice(self):
        """G1: after a 401 the library refreshes and re-sends. A refresh that changed nothing (it failed, which
        the library swallows) would re-send the same rejected token."""
        import garminconnect

        self.assertTrue(gg.install_no_retries())
        garmin_paths.install_path_guard()
        garmin_paths.allow_plan_writes({"create"})
        self.addCleanup(garmin_paths.allow_plan_writes, ())
        for call in (
            lambda g: g.get_stats("2026-11-01"),
            lambda g: g.client.connectapi("/course-service/course/1"),
            lambda g: g.client.post("connectapi", "/workout-service/workout", json={"a": 1}, api=True),
        ):
            garmin, session = real_garmin(self)
            refreshed = []
            garmin.client._refresh_session = lambda: refreshed.append(1)
            session.script = [Response(401), Response(200, {"second": True})]
            with (
                self.subTest(call=call),
                self.assertRaises(
                    (garminconnect.GarminConnectAuthenticationError, garminconnect.GarminConnectConnectionError)
                ) as cm,
            ):
                call(garmin)
            self.assertEqual((len(session.sent), refreshed), (1, [1]))
            self.assertEqual(tool_errors.classify_exception(cm.exception)[0], tool_errors.LOGIN)

    def test_after_a_refresh_that_worked_the_request_goes_out_with_the_new_token(self):
        """What remains, on purpose: one more request, with other headers than the rejected one."""
        self.assertTrue(gg.install_no_retries())
        garmin, session = real_garmin(self)
        new = fake_secret(24)
        garmin.client._refresh_session = lambda: setattr(garmin.client, "di_token", new)
        session.script = [Response(401), Response(200, {"totalSteps": 7, "privacyProtected": False})]
        self.assertEqual(garmin.get_stats("2026-11-01")["totalSteps"], 7)
        first, second = (headers["Authorization"] for headers in session.headers)
        self.assertNotEqual(first, second)
        self.assertEqual(second, "Bearer " + new)
        # The next call is a call of its own: it is sent, also when its headers equal the last one's.
        session.script = [Response(200, {"totalSteps": 8, "privacyProtected": False})]
        self.assertEqual(garmin.get_stats("2026-11-01")["totalSteps"], 8)
        self.assertEqual(len(session.sent), 3)

    def test_a_missing_display_name_costs_one_profile_request(self):
        """G1: the reload behind a missing display name tried three times, a second apart."""
        import garminconnect
        import requests
        from garminconnect.api import base

        self.assertTrue(gg.install_no_retries())
        for failure in (Response(500), Response(503), requests.ReadTimeout("slow"), requests.ConnectionError("reset")):
            garmin, session = self.unnamed([failure] * 3)
            with (
                self.subTest(failure=type(failure).__name__),
                mock.patch.object(base.time, "sleep") as sleep,
                self.assertRaises(garminconnect.GarminConnectConnectionError),
            ):
                garmin.get_stats("2026-11-01")
            self.assertEqual((len(session.sent), sleep.call_count), (1, 0))
        # A profile that names nobody: the library asks three times, gets the one answer three times, and goes
        # on as it does after three answers (no display name: no data request).
        garmin, session = self.unnamed([Response(200, {"fullName": "x"})] * 3)
        with mock.patch.object(base.time, "sleep"), self.assertRaises(garminconnect.GarminConnectConnectionError):
            garmin.get_stats("2026-11-01")
        self.assertEqual(len(session.sent), 1)
        # And one that does: the profile request, then the data request.
        garmin, session = self.unnamed(
            [Response(200, {"displayName": "MyName"}), Response(200, {"totalSteps": 1, "privacyProtected": False})]
        )
        garmin.get_stats("2026-11-01")
        self.assertEqual([url.rsplit("/", 1)[1] for _, url, _ in session.sent], ["socialProfile", "MyName"])

    def test_a_login_with_stored_tokens_is_one_request_per_profile_url(self):
        import garminconnect
        from garminconnect.api import base

        self.assertTrue(gg.install_no_retries())
        for script, sent, error in (
            ([Response(503)] * 6, 1, garminconnect.GarminConnectConnectionError),
            (
                [Response(200, {"displayName": "MyName"}), Response(502), Response(502), Response(502)],
                2,
                garminconnect.GarminConnectConnectionError,
            ),
            (
                [Response(200, {"displayName": "MyName"}), Response(200, {"no": "userData"})] + [Response(200)] * 4,
                2,
                garminconnect.GarminConnectAuthenticationError,
            ),
            (
                [
                    Response(200, {"displayName": "MyName"}),
                    Response(200, {"userData": {"measurementSystem": "metric"}}),
                ],
                2,
                None,
            ),
        ):
            garmin, session = self.unnamed(script)
            with self.subTest(sent=sent, error=error), mock.patch.object(base.time, "sleep") as sleep:
                if error is None:
                    garmin.login(self.tokens())
                    self.assertEqual((garmin.display_name, garmin.unit_system), ("MyName", "metric"))
                else:
                    with self.assertRaises(error):
                        garmin.login(self.tokens())
                self.assertEqual((len(session.sent), sleep.call_count), (sent, 0))

    def test_without_the_hook_the_profile_load_would_ask_three_times(self):
        import garminconnect
        from garminconnect.api import base

        garmin, session = self.unnamed([Response(500)] * 3)
        with (
            mock.patch.object(base.time, "sleep") as sleep,
            self.assertRaises(garminconnect.GarminConnectConnectionError),
        ):
            garmin.get_stats("2026-11-01")
        self.assertEqual((len(session.sent), sleep.call_count), (3, 2))
        garmin, session = real_garmin(self)
        garmin.client._refresh_session = lambda: None
        session.script = [Response(401), Response(401)]
        with self.assertRaises(garminconnect.GarminConnectAuthenticationError):
            garmin.get_stats("2026-11-01")
        self.assertEqual(len(session.sent), 2)  # the same token, twice

    def test_without_the_hook_the_library_would_retry(self):
        """The reason for the hook: garminconnect 0.3.3 and later send a failed call up to 4 times."""
        import garminconnect

        garmin, session = real_garmin(self)
        if not hasattr(garmin, "retry_attempts"):
            self.skipTest("needs garminconnect 0.3.3 or later (0.3.2 has no retries)")
        self.assertEqual(garmin.retry_attempts, 3)
        session.script = [Response(503), Response(503), Response(503), Response(503)]
        module = sys.modules[type(garmin).connectapi.__module__]
        with (
            mock.patch.object(module.time, "sleep") as sleep,
            self.assertRaises(garminconnect.GarminConnectConnectionError),
        ):
            garmin.connectapi("/course-service/course/1")
        self.assertEqual((len(session.sent), sleep.call_count), (4, 3))


@unittest.skipUnless(HAVE_GARMINCONNECT, NEEDS)
class ErrorGroups(unittest.TestCase):
    """Each HTTP status, as the installed library raises it, still gets the same fixed group."""

    def setUp(self):
        keep_hooks(self)
        quiet(self, "garminconnect", "garmin_ext")
        gg.install_no_retries()
        garmin_paths.install_path_guard()

    # A 401 goes out once too: the refresh below changes nothing, and the same token is not sent again.
    CASES = (
        (401, tool_errors.LOGIN, 1),
        (429, tool_errors.RATE_LIMITED, 1),
        (404, tool_errors.NO_DATA, 1),
        (400, tool_errors.BAD_INPUT, 1),
        (403, tool_errors.UNAVAILABLE, 1),
        (500, tool_errors.UNAVAILABLE, 1),
        (503, tool_errors.UNAVAILABLE, 1),
        (409, tool_errors.INTERNAL, 1),
        (427, tool_errors.RATE_LIMITED, 1),
    )

    def test_the_words_of_garmins_answer_never_pick_the_group(self):
        """G4: the library appends the answer's message to its own text."""
        for status, said, group in (
            (500, "Unauthorized", tool_errors.UNAVAILABLE),
            (403, "User is not authenticated", tool_errors.UNAVAILABLE),
            (400, "rate limit exceeded", tool_errors.BAD_INPUT),
            (404, "authentication failed", tool_errors.NO_DATA),
            (500, "see (401)", tool_errors.UNAVAILABLE),
            (409, "Too Many Requests (429)", tool_errors.INTERNAL),
        ):
            for call in (
                lambda g: g.connectapi("/course-service/course/1"),
                lambda g: g.client.connectapi("/course-service/course/1"),
                lambda g: g.get_stats("2026-11-01"),
            ):
                garmin, session = real_garmin(self)
                session.script = [Response(status, {"message": said})]
                with self.subTest(status=status, said=said), self.assertRaises(Exception) as cm:
                    call(garmin)
                self.assertEqual(tool_errors.classify_exception(cm.exception)[0], group)
                self.assertEqual(tool_errors.classify_text(f"Error retrieving stats: {cm.exception}")[0], group)

    def test_network_failures_of_the_raw_client_are_unavailable(self):
        """G6: the raw client (the plan's writes, the course read) raises them without the wrapper's text."""
        import requests

        class NotJson(Response):
            def json(self):
                raise requests.exceptions.JSONDecodeError("Expecting value", "", 0)

        for failure in (
            requests.exceptions.ChunkedEncodingError("Connection broken: IncompleteRead(0 bytes read)"),
            requests.exceptions.SSLError(""),
            requests.exceptions.SSLError("certificate verify failed"),
            requests.exceptions.ContentDecodingError(""),
            NotJson(200),
        ):
            for call in (
                lambda g: g.client.connectapi("/course-service/course/1"),
                lambda g: g.connectapi("/course-service/course/1"),
            ):
                garmin, session = real_garmin(self)
                session.script = [failure]
                with self.subTest(failure=type(failure).__name__), self.assertRaises(Exception) as cm:
                    call(garmin)
                self.assertEqual(tool_errors.classify_exception(cm.exception)[0], tool_errors.UNAVAILABLE)
                self.assertEqual(len(session.sent), 1)

    def test_garmin_connectapi(self):
        import garminconnect

        for status, group, requests_sent in self.CASES:
            garmin, session = real_garmin(self)
            garmin.client._refresh_session = lambda: None  # a 401 is sent again once after a refresh
            session.script = [Response(status, {"message": "Garmin says no"})] * 2
            with self.subTest(status=status), self.assertRaises(Exception) as cm:  # typed below
                garmin.connectapi("/course-service/course/1")
            self.assertIsInstance(
                cm.exception,
                (
                    garminconnect.GarminConnectConnectionError,
                    garminconnect.GarminConnectAuthenticationError,
                    garminconnect.GarminConnectTooManyRequestsError,
                ),
            )
            self.assertEqual(tool_errors.classify_exception(cm.exception)[0], group)
            self.assertEqual(len(session.sent), requests_sent)

    def test_the_raw_client_keeps_api_error_and_the_status(self):
        """plan_writes.classify reads "API Error <status>" from the raw client's text (the plan's writes)."""
        import garminconnect
        import plan_writes

        want = {404: plan_writes.GONE, 429: plan_writes.RATE, 400: plan_writes.REJECTED, 503: plan_writes.MAYBE}
        for status, kind in want.items():
            garmin, session = real_garmin(self)
            session.script = [Response(status, {"message": "Garmin says no"})]
            with self.subTest(status=status), self.assertRaises(garminconnect.GarminConnectConnectionError) as cm:
                garmin.client.connectapi("/workout-service/workout/5")
            self.assertRegex(str(cm.exception), rf"^API Error {status}\b")
            self.assertEqual(plan_writes.classify(cm.exception), kind)

    def test_a_request_without_a_login_never_leaves(self):
        import garminconnect
        import plan_writes

        garmin, session = real_garmin(self)
        garmin.client.di_token = None
        with self.assertRaises(garminconnect.GarminConnectAuthenticationError) as cm:
            garmin.client.connectapi("/workout-service/workout/5")
        self.assertEqual(session.sent, [])
        self.assertEqual(plan_writes.classify(cm.exception), plan_writes.NEVER_SENT)
        self.assertEqual(tool_errors.classify_exception(cm.exception)[0], tool_errors.LOGIN)

    def test_a_refused_path_is_bad_input_through_the_librarys_wrapper(self):
        import garminconnect

        garmin, session = real_garmin(self)
        for wrapper in (garmin.connectapi, garmin.download):
            with self.assertRaises(garminconnect.GarminConnectConnectionError) as cm:
                wrapper("workout-service/fbt-adaptive/x-/../../userprofile-service/userprofile")
            self.assertEqual(
                tool_errors.classify_exception(cm.exception)[:2], (tool_errors.BAD_INPUT, tool_errors.GENERIC_DETAIL)
            )
            with self.assertRaises(garminconnect.GarminConnectConnectionError) as cm:
                wrapper("metrics-service/metrics/maxmet/daily/2026-11-01?x=1")  # the guard, before the library's own
            self.assertEqual(tool_errors.classify_exception(cm.exception)[0], tool_errors.BAD_INPUT)
            self.assertNotIn("maxmet", tool_errors.classify_exception(cm.exception)[3])
        self.assertEqual(session.sent, [])

    def test_an_id_that_is_not_a_whole_number_is_bad_input(self):
        garmin, session = real_garmin(self)
        for value in ("abc", "1.9", 1.9, 0, -3, True):
            with self.subTest(value=value), self.assertRaises(ValueError) as cm:
                garmin.get_activity(value)
            if value == 1.9 and "whole number" not in str(cm.exception):
                continue  # garminconnect 0.3.2 cut 1.9 to 1 and sent it
            self.assertEqual(
                tool_errors.classify_exception(tool_errors.KnownFailure(str(cm.exception)))[0], tool_errors.BAD_INPUT
            )
        self.assertLessEqual(len(session.sent), 1)


@unittest.skipUnless(HAVE_GARMINCONNECT, NEEDS)
class Paths(unittest.TestCase):
    """The paths the library builds for the tools pass the guard, with the same URL on the wire."""

    def setUp(self):
        keep_hooks(self)
        quiet(self, "garminconnect", "garmin_ext")
        garmin_paths.install_path_guard()

    def sent_paths(self, session):
        return [url.split("garmin.com", 1)[1] for _, url, _ in session.sent]

    def test_a_display_name_with_a_space_or_an_accent_keeps_working(self):
        import urllib.parse

        for name in (
            "MyName",
            "My Name",
            "Ívar",
            "first.last",
            "a_b-c~d",
            "name@example.com",
            "O'Brien",
            "first..last",
            "a..",
            "..b",
            "a...b",
        ):  # ".." inside a name is no dot segment (G5)
            garmin, session = real_garmin(self, display_name=name)
            session.script = [Response(200, {"totalSteps": 1, "privacyProtected": False})]
            with self.subTest(name=name):
                garmin.get_stats("2026-11-01")
                (path,) = self.sent_paths(session)
                self.assertTrue(garmin_paths.garmin_path_ok(path))
                self.assertEqual(urllib.parse.unquote(path), "/usersummary-service/usersummary/daily/" + name)
                garmin.get_personal_record()
                self.assertEqual(
                    urllib.parse.unquote(self.sent_paths(session)[-1]),
                    "/personalrecord-service/personalrecord/prs/" + name,
                )

    def test_a_display_name_that_would_change_the_path_is_refused(self):
        import garminconnect

        for name in (
            "a/../../userprofile-service",
            "..",
            ".",
            "...",
            "a/b",
            "a?b=c",
            "a#b",
            "a\\b",
            "50%",
            "a\nb",
            "..;",
            "..;x",
            " .. ",
        ):
            garmin, session = real_garmin(self, display_name=name)
            with self.subTest(name=name), self.assertRaises(garminconnect.GarminConnectConnectionError) as cm:
                garmin.get_stats("2026-11-01")
            self.assertEqual(tool_errors.classify_exception(cm.exception)[0], tool_errors.BAD_INPUT)
            self.assertEqual(session.sent, [])

    def test_a_display_name_the_guard_refuses_is_one_warning_that_never_quotes_it(self):
        gg.install_no_retries()
        for name, words in (("50%off", "a percent sign"), ("a/b#c", "a hash sign and a slash"), ("..", "only dots")):
            gg._NAME_WARNED["done"] = False
            garmin, session = real_garmin(self, display_name=None)
            session.script = [Response(200, {"displayName": name}), Response(200, {"displayName": name})]
            with self.subTest(name=name), self.assertLogs("garmin_ext.guard", "WARNING") as logs:
                garmin._load_social_profile()
                garmin._load_social_profile()  # the second load of the process says nothing more
                logging.getLogger("garmin_ext.guard").warning("end")
            self.assertEqual(len(logs.records), 2)
            said = logs.records[0].getMessage()
            self.assertIn(f"display name holds {words}, which a request path may not hold", said)
            self.assertNotIn(name, said)
        gg._NAME_WARNED["done"] = False
        garmin, session = real_garmin(self, display_name=None)
        session.script = [Response(200, {"displayName": "first..last"})]
        with self.assertNoLogs("garmin_ext.guard", "WARNING"):
            garmin._load_social_profile()

    def test_queries_travel_as_params_never_in_the_path(self):
        garmin, session = real_garmin(self)
        garmin.get_lactate_threshold()
        garmin.get_lactate_threshold()
        garmin.get_gear("12345")
        garmin.get_endurance_score("2026-10-01", "2026-11-01")
        garmin.get_progress_summary_between_dates("2026-10-01", "2026-11-01")
        garmin.get_activities(0, 5)
        paths = self.sent_paths(session)
        for path in paths:
            with self.subTest(path=path):
                self.assertTrue(garmin_paths.garmin_path_ok(path))
        if hasattr(garmin, "get_user_timezone"):  # 0.3.19 and later
            self.assertEqual([p for p in paths if "?" in p], [])
            # "today" follows the Garmin profile's time zone: one profile request per client, then cached.
            zone = [p for p in paths if p.startswith("/userprofile-service/userprofile/personal-information/")]
            self.assertEqual(zone, ["/userprofile-service/userprofile/personal-information/MyName"])
            self.assertEqual(paths.index(zone[0]), 0)
            self.assertEqual(len([p for p in paths if "latestLactateThreshold" in p]), 2)
            power = [kw for _, url, kw in session.sent if "/powerToWeight/latest/" in url]
            self.assertEqual([kw.get("params") for kw in power], [{"sport": "Running"}] * 2)
            gear = [kw for _, url, kw in session.sent if url.endswith("/gear-service/gear/filterGear")]
            self.assertEqual([kw.get("params") for kw in gear], [{"userProfilePk": "12345"}])

    def test_a_failed_time_zone_lookup_never_fails_the_call(self):
        garmin, session = real_garmin(self)
        if not hasattr(garmin, "get_user_timezone"):
            self.skipTest("needs garminconnect 0.3.19 or later (the profile time zone)")
        session.script = [Response(503)]
        answer = garmin.get_lactate_threshold()
        self.assertEqual(set(answer), {"speed_and_heart_rate", "power"})
        self.assertEqual(len(session.sent), 3)
        garmin.get_lactate_threshold()
        self.assertEqual(len(session.sent), 5)  # the lookup is not tried again


@unittest.skipUnless(HAVE_GARMINCONNECT, NEEDS)
class TokenFile(unittest.TestCase):
    """install_atomic_token_dump() on the real Client: the library's own protections stay."""

    def setUp(self):
        keep_hooks(self)
        quiet(self, "garminconnect", "garmin_ext")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.realpath(tmp.name)
        self.assertTrue(gg.install_atomic_token_dump())
        self.garmin, self.session = real_garmin(self)
        self.client = self.garmin.client
        self.client.di_refresh_token, self.client.di_client_id = fake_secret(8), "CLIENT"

    def test_the_file_is_written_owner_only_and_reads_back(self):
        from garminconnect.client import Client

        folder = os.path.join(self.dir, "tokens")
        os.mkdir(folder, 0o755)
        self.client.dump(folder)
        target = os.path.join(folder, "garmin_tokens.json")
        self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
        self.assertEqual(os.listdir(folder), ["garmin_tokens.json"])
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(set(json.load(handle)), {"di_token", "di_refresh_token", "di_client_id"})
        other = Client()
        other.load(folder)  # the format the library itself reads (and 0.3.2 wrote)
        self.assertEqual(other.di_refresh_token, self.client.di_refresh_token)

    def test_a_token_file_written_by_0_3_2_loads(self):
        from garminconnect.client import Client

        target = os.path.join(self.dir, "garmin_tokens.json")
        with open(target, "w", encoding="utf-8") as handle:  # 0.3.2: Path.write_text(json.dumps(...))
            handle.write(json.dumps({"di_token": "t", "di_refresh_token": "r", "di_client_id": "c"}))
        client = Client()
        client.load(self.dir)
        self.assertEqual((client.di_token, client.di_refresh_token, client.di_client_id), ("t", "r", "c"))

    def test_the_tokens_are_serialised_under_the_librarys_lock(self):
        lock = getattr(self.client, "_token_lock", None)
        if lock is None:
            self.skipTest("needs garminconnect 0.3.10 or later (Client._token_lock)")
        held = []
        original = self.client.dumps
        self.client.dumps = lambda: (held.append(lock._is_owned()), original())[1]
        self.client.dump(self.dir)
        self.assertEqual(held, [True])
        with lock:  # an RLock: the library's refresh calls dump() while it holds it
            self.client.dump(self.dir)
        self.assertEqual(held, [True, True])

    def test_a_symlinked_token_folder_is_refused(self):
        from garminconnect import client as gc_client

        if not callable(getattr(gc_client, "token_file_path", None)):
            self.skipTest("needs garminconnect 0.3.10 or later (token_file_path)")
        real = os.path.join(self.dir, "real")
        os.mkdir(real)
        link = os.path.join(self.dir, "link")
        os.symlink(real, link)
        with self.assertLogs("garmin_ext.guard", "WARNING") as logs, self.assertRaises(ValueError):
            self.client.dump(link)
        self.assertEqual(os.listdir(real), [])
        self.assertEqual(
            [r.getMessage() for r in logs.records], ["call guard: the Garmin token file was not written (ValueError)"]
        )
        self.assertNotIn(self.dir, logs.output[0])

    def test_a_refresh_rewrites_the_token_file_through_the_wrapper(self):
        self.client.dump(self.dir)
        self.client._tokenstore_path = self.dir
        new_refresh = fake_secret(8)

        def refreshed():
            self.client.di_refresh_token = new_refresh

        self.client._refresh_di_token = refreshed
        with mock.patch.object(gg, "write_private_atomic", wraps=gg.write_private_atomic) as write:
            self.client._refresh_session()
        self.assertEqual(write.call_count, 1)
        with open(os.path.join(self.dir, "garmin_tokens.json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["di_refresh_token"], new_refresh)


@unittest.skipUnless(HAVE_GARMINCONNECT, NEEDS)
class RefreshLockOrder(unittest.TestCase):
    """A tool call's refresh (the library's _token_lock, then the guard's refresh lock) and the token
    publisher's (launch._refresh_app_token) never wait for each other."""

    def setUp(self):
        from test_launch_support import load_launch, Stubs

        keep_hooks(self)
        quiet(self, "garminconnect", "garmin_ext")
        self.launch = load_launch(self, Stubs().modules)
        self.launch._GUARD = gg.GarminGuard(zone="UTC")
        self.garmin, self.session = real_garmin(self)
        self.client = self.garmin.client
        self.refreshes = []
        self.client._refresh_di_token = lambda: self.refreshes.append(threading.current_thread().name)
        self.client._token_expires_soon = lambda: True
        self.assertTrue(gg.install_refresh_lock(self.launch._GUARD.refresh_lock))

    def test_a_tool_call_and_the_publisher_refresh_side_by_side(self):
        rounds = 200
        errors = []

        def tool():
            try:
                for _ in range(rounds):
                    self.client.connectapi("/course-service/course/1")
            except Exception as exc:  # noqa: BLE001 - reported below
                errors.append(exc)

        def publisher():
            try:
                with mock.patch.object(self.launch, "_app_garmin_client", return_value=self.client):
                    for _ in range(rounds):
                        self.launch._refresh_app_token()
            except Exception as exc:  # noqa: BLE001 - reported below
                errors.append(exc)

        threads = [
            threading.Thread(target=tool, name="tool", daemon=True),
            threading.Thread(target=publisher, name="publisher", daemon=True),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        self.assertEqual([t.name for t in threads if t.is_alive()], [], "the two refresh paths deadlocked")
        self.assertEqual(errors, [])
        self.assertEqual(len(self.session.sent), rounds)
        self.assertEqual(self.refreshes.count("publisher"), rounds)
        self.assertGreaterEqual(self.refreshes.count("tool"), rounds)
        self.assertFalse(self.launch._GUARD.refresh_lock.locked())


@unittest.skipUnless(HAVE_GARMINCONNECT, NEEDS)
class LogPrivacy(unittest.TestCase):
    """A failed call as the installed library logs it: one fixed line, no path, no answer, no traceback."""

    def test_a_failed_call_is_one_fixed_line(self):
        import io

        import garminconnect
        import log_privacy

        keep_hooks(self)
        gg.install_no_retries()
        library = logging.getLogger("garminconnect")
        saved = (library.handlers[:], library.propagate)
        self.addCleanup(lambda: (library.__setattr__("handlers", saved[0]), library.__setattr__("propagate", saved[1])))
        out = logging.getLogger(log_privacy.OUT_LOGGER)
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
        out.addHandler(handler)
        self.addCleanup(out.removeHandler, handler)
        saved_out = (out.propagate, out.level)
        out.propagate, out.level = False, logging.INFO
        self.addCleanup(lambda: (out.__setattr__("propagate", saved_out[0]), out.setLevel(saved_out[1])))
        log_privacy.quiet_libraries()
        name = "Private Display Name"
        garmin, session = real_garmin(self, display_name=name)
        session.script = [Response(500, {"message": "secret answer of Garmin"})]
        with self.assertRaises(garminconnect.GarminConnectConnectionError):
            garmin.get_stats("2026-11-01")
        text = stream.getvalue()
        self.assertEqual(
            text.splitlines(),
            [
                "ERROR garmin_ext.garmin_library garmin library: one ERROR line of garminconnect was hidden "
                "(it may quote a Garmin path or answer); exception GarminConnectConnectionError"
            ],
        )
        for private in (name, "Private", "usersummary", "secret answer", "Traceback"):
            self.assertNotIn(private, text)


if __name__ == "__main__":
    unittest.main()
