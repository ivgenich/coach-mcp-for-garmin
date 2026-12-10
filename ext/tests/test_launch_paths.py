"""Tests for launch.py: the argument checks before Garmin and the Garmin request path guard (garmin_paths.py,
re-exported by launch.py), on its own and through the server.

    cd ext && python -m unittest discover -s tests -t tests -p test_launch_paths.py

Shared helpers: test_launch_support.py.
"""

from __future__ import annotations

import importlib.util
import json
import re
import socket
import unittest
from unittest import mock

import garmin_paths
import mcp2_compat
import tool_errors

from test_launch_support import (
    call_tools,
    captured_records,
    ERAS,
    fake_garmin_session,
    fake_secret,
    HAVE_UPSTREAM,
    keep_own_attr,
    keep_tracing_hooks,
    LINE_RE,
    load_launch,
    quiet,
    RealServerCase,
    Stubs,
    tool_error_records,
    UpstreamCase,
    without_request_hooks,
)

# The property-based tests (PathGuardProperties) need Hypothesis; the full CI leg installs it.
HAVE_HYPOTHESIS = importlib.util.find_spec("hypothesis") is not None


class CallerValuesThroughTheServer(RealServerCase):
    """Caller values through the real server and upstream's own tools, with the
    Garmin login failed: a value never picks the group and never reaches the
    log."""

    def test_fit_data_ids(self):
        # A huge id is a whole number, so the call reaches Garmin and fails on the login. An id that int()
        # refuses is bad input with the number detail, even when it holds the login words.
        server = self.serve()  # first: main() picks the login text (the hosted server's here)
        login = tool_errors.client_text(tool_errors.LOGIN)
        number = tool_errors.client_text(tool_errors.BAD_INPUT, detail=tool_errors.NUMBER_DETAIL)
        cases = (
            ("1" * 47, login, tool_errors.LOGIN),
            ("x\ngarmin login", number, tool_errors.BAD_INPUT),
            ("1:2", number, tool_errors.BAD_INPUT),
            ("rate limit " + "a" * 5000, number, tool_errors.BAD_INPUT),
        )
        for mode in ERAS:
            with captured_records() as records:
                results = call_tools(
                    server,
                    mode,
                    [("get_activity_fit_data", {"activity_id": activity_id}) for activity_id, _, _ in cases],
                )
            lines = tool_error_records(records)
            self.assertEqual(len(lines), len(cases))
            for (activity_id, text, group), result, record in zip(cases, results, lines):
                with self.subTest(mode=mode, activity_id=activity_id[:20]):
                    self.assertTrue(result.is_error)
                    self.assertEqual([block.text for block in result.content], [text])
                    self.assertEqual(LINE_RE.match(record.getMessage()).groups(), ("get_activity_fit_data", group))
                    self.assertNotIn("\n", record.getMessage())
                    self.assertIsNone(record.exc_info)

    def test_a_bad_limit_is_logged_by_field_name_only(self):
        value = fake_secret()
        server = self.serve()
        for mode in ERAS:
            with captured_records() as records:
                (result,) = call_tools(server, mode, [("get_activities", {"limit": value})])
            with self.subTest(mode=mode):
                self.assertTrue(result.is_error)
                self.assertEqual(
                    [block.text for block in result.content],
                    [tool_errors.client_text(tool_errors.BAD_INPUT, detail="limit must be a whole number")],
                )
                (record,) = tool_error_records(records)
                self.assertEqual(
                    record.getMessage(),
                    "tool error: tool=get_activities group=bad_input: ValidationError: limit must be a whole number",
                )
                self.assertEqual([r.getMessage() for r in records if value in r.getMessage()], [])


# --- The Garmin path guard and the argument checks (security fix, 25 Nov 2026) ----------------------------

TRAVERSAL_ID = "x-/../../../userprofile-service/userprofile/personal-information"
CANONICAL_UUID = "0f8fad5b-d9cb-469f-a165-70867728950e"
# Each would reach a Garmin path as given: upstream's get_workout_by_id takes any id holding "-" for a UUID.
BAD_WORKOUT_IDS = (
    TRAVERSAL_ID,
    "x-%2f..",
    "x-/%2e%2e/a",
    "x-?a=1",
    "x-#f",
    "123\n",
    CANONICAL_UUID + "\n",
    True,
    0,
    -1,
    "1 2",
    "0123",
    1.5,
    None,
    10**19,
    "١٢٣",
)
GOOD_WORKOUT_IDS = (123, "123", CANONICAL_UUID)
# date.fromisoformat() on Python 3.12 accepts the first three; the regex refuses all of them.
BAD_DATES = (
    "20261101/x",
    "20261101?x",
    "20261101#x",
    "2026-W01-1",
    "20260101",
    "2026-02-30",
    "2026-11-01\n",
    "٢٠٢٦-11-01",
    20261101,
)
BAD_PATHS = (
    TRAVERSAL_ID,
    "workout-service/fbt-adaptive/x-%2f..",
    "a/%2e%2e/b",
    "workout-service/x-?a=1",
    "workout-service/x-#f",
    "workout-service/123\n",
    "a//b",
    "a\\b",
    "a/./b",
    "./a",
    "a/.",
    "a\tb",
    "a/\u00a0b",
    "a/\uff0e\uff0e/b",
    "a/\uff0fb",
    "a/\u2024\u2024/b",
    "a/\x7f",
    "",
    "metrics-service/metrics/maxmet/daily/20261101?x/2026-11-10",
    # A query in the path: garminconnect 0.3.2 wrote these itself; 0.3.10 and later pass params=.
    "/biometric-service/stats/lactateThresholdSpeed/range/2026-01-01/2026-02-01"
    "?sport=RUNNING&aggregation=daily&aggregationStrategy=LATEST",
    "/wellness-service/wellness/dailyEvents?calendarDate=2026-11-01",
    "a/b?start=0&limit=20",
    "a/b?",
    # A percent-escape is read as the character it stands for, and an escaped slash is never allowed.
    "a%2Fb",
    "a%2fb",
    "a/%2E%2E/b",
    "a/%2e/b",
    "%2e%2e",
    "a%3Fb=1",
    "a%23b",
    "a%5Cb",
    "a%0Ab",
    "a%09b",
    "a%00b",
    "a%7Fb",
    "a%25b",
    "a%252e%252e",
    "a%",
    "a%zz",
    "a%2",
    "a%FFb",
    "a%C3b",
    "a%C2%A0b",
    "a%EF%BC%8Fb",
    "a%2F%2Fb",
    "a/%20/../b",
)
GOOD_PATHS = (
    "/course-service/course/1",
    "workout-service/workout/123",
    f"workout-service/fbt-adaptive/{CANONICAL_UUID}",
    "/biometric-service/stats/lactateThresholdSpeed/range/2026-01-01/2026-02-01",
    # garminconnect puts the owner's display name in some paths: a space or a letter such as "Í"
    # must pass (requests percent-encodes them; neither changes the path's structure).
    "/usersummary-service/usersummary/daily/My Name",
    "/personalrecord-service/personalrecord/prs/Ívar",
    "/personalrecord-service/personalrecord/prs/E\u0301va",
    # garminconnect 0.3.10 and later percent-encode the display name themselves.
    "/usersummary-service/usersummary/daily/My%20Name",
    "/personalrecord-service/personalrecord/prs/%C3%8Dvar",
    "/personalrecord-service/personalrecord/prs/E%CC%81va",
    "/usersummary-service/usersummary/daily/a%40b.c",
    "/usersummary-service/usersummary/daily/first%2Elast",
)


class RefusedPath:
    def assert_refused(self):
        """The guard's refusal. By its text, not its class: the guard on garminconnect's Client may be the one
        an earlier test's fresh import of launch installed (patch() never wraps it twice)."""
        return self.assertRaisesRegex(tool_errors.KnownFailure, "^" + re.escape(self.launch.PATH_REFUSED_TEXT) + "$")


class PathRules(RefusedPath, unittest.TestCase):
    """launch.garmin_path_ok() and refused_argument(), the rules alone. Standard library only."""

    def test_launch_serves_the_same_guard(self):
        launch = load_launch(self, Stubs().modules)
        self.assertIs(launch.garmin_path_ok, garmin_paths.garmin_path_ok)
        self.assertIs(launch.check_garmin_path, garmin_paths.check_garmin_path)
        self.assertIs(launch.refused_argument, garmin_paths.refused_argument)
        self.assertIs(launch.GarminPathRefused, garmin_paths.GarminPathRefused)

    def setUp(self):
        self.launch = load_launch(self, Stubs().modules)

    def test_bad_paths_are_refused_and_plain_ones_pass(self):
        for path in BAD_PATHS + (None, b"a/b", 7):
            with self.subTest(path=path):
                self.assertFalse(self.launch.garmin_path_ok(path))
                with self.assert_refused():
                    self.launch.check_garmin_path(path)
        for path in GOOD_PATHS:
            with self.subTest(path=path):
                self.assertTrue(self.launch.garmin_path_ok(path))

    def test_a_query_in_the_path_is_refused(self):
        """garminconnect 0.3.2 wrote a few queries into its paths and the guard let those names through;
        0.3.10 and later pass every query as params= (and refuse a "?" in a path themselves)."""
        for path in ("a/b?a=1", "a/b?sport=RUNNING", "a/b?start=0&limit=20", "a/b?", "?", "a%3Fb"):
            with self.subTest(path=path):
                self.assertFalse(self.launch.garmin_path_ok(path))

    def test_an_escape_is_read_as_its_character(self):
        ok = self.launch.garmin_path_ok
        for raw, escaped in (
            ("a/My Name", "a/My%20Name"),
            ("a/\u00cdvar", "a/%C3%8Dvar"),
            ("a/x@y", "a/x%40y"),
            ("a/b.c", "a/b%2Ec"),
            ("a/b", "a/%62"),
        ):
            with self.subTest(escaped=escaped):
                self.assertTrue(ok(raw))
                self.assertTrue(ok(escaped))
        for raw, escaped in (
            ("a/../b", "a/%2e%2e/b"),
            ("a#b", "a%23b"),
            ("a\\b", "a%5cb"),
            ("a\nb", "a%0ab"),
            ("a/\uff0fb", "a/%EF%BC%8Fb"),
            ("a/./b", "a/%2E/b"),
        ):
            with self.subTest(escaped=escaped):
                self.assertFalse(ok(raw))
                self.assertFalse(ok(escaped))
        # Never decoded twice, never a hidden slash, never bytes that are not UTF-8.
        for path in ("a%252e%252e%252fb", "a%2fb", "a%2Fb", "a%ff", "a%", "a%4", "a%g1"):
            with self.subTest(path=path):
                self.assertFalse(ok(path))

    def test_the_refusal_is_bad_input_raised_wrapped_or_answered(self):
        refused = self.launch.GarminPathRefused()
        self.assertNotIn("..", str(refused))
        self.assertEqual(
            tool_errors.classify_exception(refused)[:2], (tool_errors.BAD_INPUT, tool_errors.GENERIC_DETAIL)
        )
        try:
            try:
                raise refused
            except ValueError as exc:
                raise ConnectionError(f"Connection error: {exc}") from exc
        except ConnectionError as wrapped:
            self.assertEqual(tool_errors.classify_exception(wrapped)[0], tool_errors.BAD_INPUT)
        self.assertEqual(
            tool_errors.classify_text(f"Error retrieving workout: Connection error: {refused}"),
            (tool_errors.BAD_INPUT, tool_errors.GENERIC_DETAIL),
        )

    def test_argument_checks(self):
        refused = self.launch.refused_argument
        for value in BAD_WORKOUT_IDS:
            with self.subTest(workout_id=value):
                self.assertEqual(
                    refused("get_workout_by_id", {"workout_id": value}), ("workout_id", tool_errors.GENERIC_DETAIL)
                )
        for value in GOOD_WORKOUT_IDS + (CANONICAL_UUID.upper(), 10**19 - 1):
            with self.subTest(workout_id=value):
                self.assertIsNone(refused("get_workout_by_id", {"workout_id": value, "raw": True}))
        good = {"start_date": "2026-11-01", "end_date": "2026-11-10"}
        self.assertIsNone(refused("get_vo2max_trend", good))
        for field in good:
            for value in BAD_DATES:
                with self.subTest(field=field, value=value):
                    self.assertEqual(
                        refused("get_vo2max_trend", {**good, field: value}), (field, tool_errors.DATE_DETAIL)
                    )
        # plan_preview's course_id goes into the course read's path: digits only (rules v2 race pacing)
        preview = {"race_date": "2027-03-05"}
        for value in ("", "0", "4242", 4242, 0, "1" * 15):
            with self.subTest(course_id=value):
                self.assertIsNone(refused("plan_preview", {**preview, "course_id": value}))
                if value not in ("", "0", 0):
                    self.assertTrue(garmin_paths.garmin_path_ok(f"course-service/course/{value}"))
        for value in (TRAVERSAL_ID, "../1", "-1", "01", "1" * 16, 10**15, -1, True, 1.5, None):
            with self.subTest(course_id=value):
                self.assertEqual(
                    refused("plan_preview", {**preview, "course_id": value}),
                    ("course_id", garmin_paths.COURSE_ID_DETAIL),
                )
        # Absent arguments are the SDK's to report; other tools have no row.
        self.assertIsNone(refused("get_workout_by_id", {}))
        self.assertIsNone(refused("get_stats", {"date": TRAVERSAL_ID}))
        self.assertIsNone(refused("get_workout_by_id", None))


def fake_garmin(test):
    """A real garminconnect.Garmin whose HTTP session records (method, url, kwargs) and answers 200 {} (no
    network: a connection attempt fails the test), with the path guard installed on garminconnect's Client
    until the test ends."""
    import garminconnect
    from garminconnect.client import Client as GarminClient

    class Response:
        status_code = 200
        text = "{}"
        content = b"{}"

        def json(self):
            return {}

    sent = []

    class Session:
        def request(self, method, url, headers=None, **kwargs):
            sent.append((method, url, kwargs))
            return Response()

    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to reach the network")

    keep_tracing_hooks(test)  # restores Client._run_request
    keep_own_attr(test, garminconnect.Garmin, "__init__")  # patch() turns the library's retries off
    fake_garmin_session(test, GarminClient, Session)
    for patcher in (
        mock.patch.object(socket.socket, "connect", refuse),
        mock.patch.object(socket, "getaddrinfo", refuse),
    ):
        patcher.start()
        test.addCleanup(patcher.stop)
    garmin = garminconnect.Garmin()
    garmin.client.di_token = fake_secret(24)
    garmin.display_name, garmin.unit_system = "MyName", "metric"
    return garmin, sent


@unittest.skipUnless(HAVE_UPSTREAM, "needs upstream garmin_mcp and garminconnect")
class PathGuardOnTheClient(RefusedPath, UpstreamCase):
    """The guard on garminconnect's Client._run_request refuses a bad path whoever builds it, before any
    request leaves, and leaves params= alone."""

    def setUp(self):
        super().setUp()
        self.launch = load_launch(self, Stubs().modules)
        self.garmin, self.sent = fake_garmin(self)
        quiet(self, "garminconnect", "mcp", "garmin_ext")
        self.launch._install_path_guard()

    def test_every_api_method_refuses_a_bad_path_and_sends_nothing(self):
        from garminconnect import GarminConnectConnectionError

        calls = (
            lambda p: self.garmin.client.connectapi(p),
            lambda p: self.garmin.client.download(p),
            lambda p: self.garmin.client.request("GET", "connectapi", p),
            lambda p: self.garmin.client.post("connectapi", p, json={}),
        )
        for path in BAD_PATHS:
            for call in calls:
                with self.subTest(path=path), self.assert_refused():
                    call(path)
            # Garmin's own wrappers re-raise it as a connection error, which still classifies as bad input.
            for wrapper in (self.garmin.connectapi, self.garmin.download):
                with self.subTest(path=path), self.assertRaises(GarminConnectConnectionError) as cm:
                    wrapper(path)
                self.assertEqual(tool_errors.classify_exception(cm.exception)[0], tool_errors.BAD_INPUT)
        self.assertEqual(self.sent, [])

    def test_plain_paths_pass_and_params_are_untouched(self):
        params = {"q": "../x?%#", "startDate": "2026-11-01"}
        self.garmin.connectapi("/course-service/course/1", params=params)
        self.garmin.get_workout_by_id(123)
        (first, second) = self.sent
        self.assertTrue(first[1].endswith("/course-service/course/1"))
        self.assertEqual(first[2]["params"], {"q": "../x?%#", "startDate": "2026-11-01"})
        self.assertTrue(second[1].endswith("/workout-service/workout/123"))

    def test_install_is_idempotent_and_survives_the_tracing_wrapper(self):
        from garminconnect.client import Client as GarminClient

        guarded = GarminClient._run_request
        self.launch._install_path_guard()
        self.assertIs(GarminClient._run_request, guarded)
        self.launch._trace_garmin_requests()
        self.assertTrue(GarminClient._run_request._coach_traced)
        self.launch._install_path_guard()
        self.assertTrue(GarminClient._run_request._coach_traced)  # not wrapped twice
        self.assertTrue(garmin_paths.path_guard_installed(GarminClient._run_request))
        with self.assert_refused():
            self.garmin.client.connectapi(TRAVERSAL_ID)
        self.assertEqual(self.sent, [])

    def test_patch_installs_it_in_full_mode_only(self):
        from garminconnect.client import Client as GarminClient

        import garminconnect

        without_request_hooks(self, GarminClient)
        keep_own_attr(self, garminconnect.Garmin, "__init__")
        if getattr(garminconnect.Garmin.__init__, "_coach_no_retries", False):
            garminconnect.Garmin.__init__ = garminconnect.Garmin.__init__.__wrapped__
        self.launch.patch(garmin_auth="key")
        self.assertFalse(garmin_paths.path_guard_installed(GarminClient._run_request))
        self.assertFalse(getattr(garminconnect.Garmin.__init__, "_coach_no_retries", False))
        self.launch.patch()
        self.assertTrue(garmin_paths.path_guard_installed(GarminClient._run_request))
        # Full mode also turns garminconnect's own retries off (the call guard decides about another try).
        self.assertTrue(garminconnect.Garmin.__init__._coach_no_retries)
        self.assertEqual(garminconnect.Garmin().retry_attempts, 0)

    def test_a_moved_hook_fails_the_build_check(self):
        from garminconnect.client import Client as GarminClient

        def _run_request(self, method, url, **kwargs):  # a bump that renamed the parameter
            return None

        # The installed garminconnect still has the hook (under the guard setUp installed): a bump that drops
        # or renames Client._run_request fails here, loudly, as well as in the build check below.
        self.assertIn("_run_request", vars(GarminClient))  # the guard, set on Client itself
        self.assertTrue(garmin_paths.path_guard_installed(GarminClient._run_request))
        self.launch._check_path_guard_hook()
        # Every class that defines it: Client (0.3.2, and the guard on any version) and the mixin (0.3.19+).
        owners = [(cls, vars(cls)["_run_request"]) for cls in GarminClient.__mro__ if "_run_request" in vars(cls)]
        for renamed in (None, "_send_request"):  # the method gone, or there under another name
            with self.subTest(renamed=renamed):
                for cls, _ in owners:
                    delattr(cls, "_run_request")
                try:
                    if renamed is not None:
                        setattr(GarminClient, renamed, owners[0][1])
                    with self.assertRaisesRegex(RuntimeError, "path guard needs a new hook"):
                        self.launch._check_path_guard_hook()
                    with self.assertRaisesRegex(RuntimeError, "path guard needs a new hook"):
                        self.launch._install_path_guard()
                finally:
                    if renamed is not None:
                        delattr(GarminClient, renamed)
                    for cls, hook in owners:
                        cls._run_request = hook
        with mock.patch.object(GarminClient, "_run_request", _run_request):
            with self.assertRaisesRegex(RuntimeError, "path guard needs a new hook"):
                self.launch._check_path_guard_hook()
        with mock.patch.object(GarminClient, "connectapi", lambda self, path, **kw: None):
            with self.assertRaisesRegex(RuntimeError, "path guard needs a new hook"):
                self.launch._check_path_guard_hook()
        with (
            mock.patch.object(GarminClient, "post", lambda self, _domain, path, **kw: self._api_call("POST", path)),
            mock.patch.object(GarminClient, "_api_call", lambda self, method, path, **kw: None, create=True),
        ):
            # A write method that goes through a helper which no longer reaches _run_request.
            with self.assertRaisesRegex(RuntimeError, "path guard needs a new hook"):
                self.launch._check_path_guard_hook()
        self.launch._check_path_guard_hook()

    def test_an_upstream_tool_that_builds_a_bad_path_answers_bad_input(self):
        garmin = self.garmin

        def catches(workout_id: str) -> str:
            """As upstream's tools: the failure becomes an "Error ...: ..." answer."""
            try:
                return json.dumps(garmin.connectapi(f"workout-service/fbt-adaptive/{workout_id}"))
            except Exception as e:  # noqa: BLE001 - upstream's pattern
                return f"Error retrieving workout: {str(e)}"

        def raises(workout_id: str) -> str:
            """A tool that lets the failure out."""
            return json.dumps(garmin.connectapi(f"workout-service/fbt-adaptive/{workout_id}"))

        FastMCP = mcp2_compat.install().FastMCP
        server = self.launch.read_only_server_class(FastMCP, {"catches", "raises"})("test")
        server.tool(name="catches", structured_output=False)(catches)
        server.tool(name="raises", structured_output=False)(raises)
        guard = mock.Mock()
        guard.cooldown.return_value = (None, None)
        with mock.patch.object(self.launch, "_GUARD", guard):
            results = call_tools(
                server, "legacy", [("catches", {"workout_id": TRAVERSAL_ID}), ("raises", {"workout_id": "x-/%2e%2e/a"})]
            )
        expected = tool_errors.client_text(tool_errors.BAD_INPUT, detail=tool_errors.GENERIC_DETAIL)
        for result in results:
            self.assertTrue(result.is_error)
            self.assertEqual([block.text for block in result.content], [expected])
        self.assertEqual(self.sent, [])
        outcomes = [c.args[1] for c in guard.after_outcome.call_args_list]
        self.assertEqual(outcomes, [tool_errors.BAD_INPUT] * 2)


class ArgumentChecksThroughTheServer(RealServerCase):
    """launch.main()'s server with upstream's real get_workout_by_id and get_vo2max_trend over a fake Garmin
    session: a bad argument answers bad input before the call guard and before Garmin; good ones reach
    Garmin."""

    def setUp(self):
        super().setUp()
        keep_tracing_hooks(self)  # main()'s patch() installs the path guard on garminconnect's Client
        from uvicorn import config as uvicorn_config

        self.uvicorn_config = uvicorn_config.LOGGING_CONFIG
        self.uvicorn_before = json.dumps(self.uvicorn_config, sort_keys=True, default=repr)
        self.server = self.serve()
        self.garmin_answering(200, {})
        self.guard = mock.Mock()
        self.guard.cooldown.return_value = (None, None)
        patcher = mock.patch.object(self.launch, "_GUARD", self.guard)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_bad_workout_ids_never_reach_the_guard_or_garmin(self):
        expected = tool_errors.client_text(tool_errors.BAD_INPUT, detail=tool_errors.GENERIC_DETAIL)
        with captured_records() as records:
            results = call_tools(
                self.server, "legacy", [("get_workout_by_id", {"workout_id": value}) for value in BAD_WORKOUT_IDS]
            )
        for value, result in zip(BAD_WORKOUT_IDS, results):
            with self.subTest(workout_id=value):
                self.assertTrue(result.is_error)
                self.assertEqual([block.text for block in result.content], [expected])
        self.assertEqual(self.garmin_requests, [])
        self.guard.before_call.assert_not_called()
        self.guard.after_outcome.assert_not_called()
        lines = [r.getMessage() for r in tool_error_records(records)]
        self.assertEqual(len(lines), len(BAD_WORKOUT_IDS))
        self.assertTrue(all("group=bad_input" in line for line in lines), lines)
        self.assertFalse(any("userprofile" in line for line in lines), lines)

    def test_good_workout_ids_reach_garmin(self):
        results = call_tools(
            self.server, "legacy", [("get_workout_by_id", {"workout_id": value}) for value in GOOD_WORKOUT_IDS]
        )
        expected = tool_errors.client_text(tool_errors.BAD_INPUT, detail=tool_errors.GENERIC_DETAIL)
        for result in results:
            self.assertNotEqual([block.text for block in result.content], [expected])
        self.assertEqual(len(self.garmin_requests), 3)
        self.assertTrue(self.garmin_requests[0].endswith("/workout-service/workout/123"))
        self.assertTrue(self.garmin_requests[1].endswith("/workout-service/workout/123"))
        self.assertTrue(self.garmin_requests[2].endswith(f"/workout-service/fbt-adaptive/{CANONICAL_UUID}"))
        self.assertEqual(self.guard.before_call.call_count, 3)

    def test_vo2max_dates(self):
        expected = tool_errors.client_text(
            tool_errors.BAD_INPUT, detail=tool_errors.DATE_DETAIL, today=self.launch._today_iso()
        )
        calls = [("get_vo2max_trend", {"start_date": value, "end_date": "2026-11-10"}) for value in BAD_DATES]
        calls += [("get_vo2max_trend", {"start_date": "2026-11-01", "end_date": value}) for value in BAD_DATES]
        for (_, arguments), result in zip(calls, call_tools(self.server, "legacy", calls)):
            with self.subTest(arguments=arguments):
                self.assertTrue(result.is_error)
                self.assertEqual([block.text for block in result.content], [expected])
        self.assertEqual(self.garmin_requests, [])
        self.guard.before_call.assert_not_called()
        (result,) = call_tools(
            self.server, "legacy", [("get_vo2max_trend", {"start_date": "2026-11-01", "end_date": "2026-11-10"})]
        )
        self.assertNotEqual([block.text for block in result.content], [expected])
        self.assertTrue(self.garmin_requests)
        self.assertTrue(all(".." not in url and "?x" not in url for url in self.garmin_requests))

    def test_stdio_leaves_uvicorns_log_config_alone(self):
        self.assertEqual(json.dumps(self.uvicorn_config, sort_keys=True, default=repr), self.uvicorn_before)


class _FlatClient:
    """garminconnect 0.3.2's layout: every request method on Client itself; _run_request builds the URL."""

    connectapi_url = "https://connectapi.garmin.com"

    def __init__(self):
        self.sent = []

    def connectapi(self, path, **kwargs):
        return self._run_request("GET", path, **kwargs)

    def request(self, method, _domain, path, **kwargs):
        return self._run_request(method, path, **kwargs)

    def post(self, _domain, path, **kwargs):
        return self._run_request("POST", path, **kwargs)

    def put(self, _domain, path, **kwargs):
        return self._run_request("PUT", path, **kwargs)

    def delete(self, _domain, path, **kwargs):
        return self._run_request("DELETE", path, **kwargs)

    def download(self, path, **kwargs):
        return self._run_request("GET", path, **kwargs)

    def _run_request(self, method, path, **kwargs):
        url = f"{self.connectapi_url}/{path.lstrip('/')}"
        self.sent.append((method, url))
        return url


class _TransportMixin:
    """garminconnect 0.3.19's layout: the request methods on a mixin, writes through _api_call, the URL built
    in _resolve_url."""

    connectapi_url = "https://connectapi.garmin.com"

    def connectapi(self, path, **kwargs):
        return self._run_request("GET", path, **kwargs)

    def request(self, method, _domain, path, **kwargs):
        return self._run_request(method, path, **kwargs)

    def _api_call(self, method, path, **kwargs):
        return self._run_request(method, path, **kwargs)

    def post(self, _domain, path, **kwargs):
        return self._api_call("POST", path, **kwargs)

    def put(self, _domain, path, **kwargs):
        return self._api_call("PUT", path, **kwargs)

    def delete(self, _domain, path, **kwargs):
        return self._api_call("DELETE", path, **kwargs)

    def download(self, path, **kwargs):
        return self._run_request("GET", path, **kwargs)

    def _resolve_url(self, path):
        return f"{self.connectapi_url}/{path.lstrip('/')}"

    def _run_request(self, method, path, **kwargs):
        url = self._resolve_url(path)
        self.sent.append((method, url))
        return url


class _OtherMixin:
    pass


class _MixinClient(_OtherMixin, _TransportMixin):
    def __init__(self):
        self.sent = []


def _handled(func):
    """As garminconnect 0.3.3 and later decorate Garmin.connectapi and download (functools.wraps)."""
    import functools

    @functools.wraps(func)
    def wrapper(self, *args, **kwargs):
        return func(self, *args, **kwargs)

    return wrapper


class _GarminBase:
    def __init__(self, client_class):
        self.client = client_class()

    @_handled
    def connectapi(self, path, **kwargs):
        return self.client.connectapi(path, **kwargs)

    @_handled
    def download(self, path, **kwargs):
        return self.client.download(path, **kwargs)


class _MixedGarmin(_GarminBase):
    """Garmin assembled from mixins: connectapi and download live on a base class."""


class PathGuardHookLayouts(unittest.TestCase):
    """check_path_guard_hook() and install_path_guard() on stand-ins for both class layouts of garminconnect
    (no library needed): 0.3.2 defines the request methods on Client, 0.3.19 and later on mixins."""

    LAYOUTS = (("flat", _FlatClient, _TransportMixin), ("mixins", _MixinClient, _TransportMixin))

    def use(self, client_class):
        import sys
        import types

        package = types.ModuleType("garminconnect")
        module = types.ModuleType("garminconnect.client")
        module.Client = client_class
        package.client, package.Garmin = module, _MixedGarmin
        patcher = mock.patch.dict(sys.modules, {"garminconnect": package, "garminconnect.client": module})
        patcher.start()
        self.addCleanup(patcher.stop)
        keep_own_attr(self, client_class, "_run_request")

    def test_a_library_function_that_reaches_the_session_by_itself_fails_the_check(self):
        """A positive match (the hook is still there) says nothing about a NEW way to send: the check also
        reads every function of the library's own modules."""
        import sys

        def shipped(function, name="garminconnect.client"):
            function.__module__ = name  # as if the library's module defined it
            return function

        def stream(self, path):
            return self._api_session.request("GET", self.connectapi_url + "/" + path)

        def quick(self, path):
            session = self.client.session
            return session.request("GET", path)

        def proxied(self, path):
            return self.client.request("GET", "connect", path)  # Client.request: through the hook

        for label, client_class, _mixin in self.LAYOUTS:
            self.use(client_class)
            module = sys.modules["garminconnect.client"]
            garmin_paths.check_path_guard_hook()
            for attach, function, uses in (
                (
                    lambda f: mock.patch.object(module, "stream", shipped(f), create=True),
                    stream,
                    "garminconnect.client:" + stream.__qualname__ + " uses self._api_session.request",
                ),
                (
                    lambda f: mock.patch.object(
                        module,
                        "Extra",
                        type("Extra", (), {"__module__": "garminconnect.client", "quick": shipped(f)}),
                        create=True,
                    ),
                    quick,
                    "uses session.request",
                ),
                (
                    lambda f: mock.patch.object(
                        module,
                        "Extra",
                        type("Extra", (), {"__module__": "garminconnect.client", "quick": staticmethod(shipped(f))}),
                        create=True,
                    ),
                    quick,
                    "uses session.request",
                ),
            ):
                with self.subTest(layout=label, uses=uses), attach(function):
                    with self.assertRaises(RuntimeError) as cm:
                        garmin_paths.check_path_guard_hook()
                    self.assertIn(uses, str(cm.exception))
                    self.assertIn("sends a request outside Client._run_request", str(cm.exception))
                    with self.assertRaises(RuntimeError):
                        garmin_paths.install_path_guard()
            # The library's guarded API, and a function a test or this repository put there, are not findings.
            with mock.patch.object(module, "proxied", shipped(proxied), create=True):
                garmin_paths.check_path_guard_hook()
            stream.__module__ = __name__
            with mock.patch.object(module, "stream", stream, create=True):
                garmin_paths.check_path_guard_hook()
        self.assertEqual(garmin_paths._session_uses(len), [])  # no Python source: nothing to read

    def test_the_hook_is_found_and_the_guard_set_on_client_on_both_layouts(self):
        for label, client_class, mixin in self.LAYOUTS:
            with self.subTest(layout=label):
                self.use(client_class)
                defined_on = client_class if label == "flat" else mixin
                mixin_method = vars(mixin)["_run_request"]
                original = vars(defined_on)["_run_request"]
                self.assertIs(garmin_paths.client_attr(client_class, "_run_request"), original)
                garmin_paths.check_path_guard_hook()
                garmin_paths.install_path_guard()
                guarded = vars(client_class)["_run_request"]  # on Client itself
                self.assertTrue(garmin_paths.path_guard_installed(guarded))
                self.assertIs(guarded.__wrapped__, original)
                self.assertIs(vars(mixin)["_run_request"], mixin_method)  # the mixin class is left alone
                garmin_paths.install_path_guard()
                self.assertIs(vars(client_class)["_run_request"], guarded)  # once
                garmin_paths.check_path_guard_hook()  # also with the guard on
                client = client_class()
                for call in (
                    lambda p: client.connectapi(p),
                    lambda p: client.download(p),
                    lambda p: client.request("GET", "connectapi", p),
                    lambda p: client.post("connectapi", p),
                    lambda p: client.put("connectapi", p),
                    lambda p: client.delete("connectapi", p),
                ):
                    with self.assertRaises(garmin_paths.GarminPathRefused):
                        call("a/../b")
                with self.assertRaises(garmin_paths.GarminMethodRefused):
                    client.post("connectapi", "workout-service/workout")
                self.assertEqual(client.sent, [])
                client.connectapi("/course-service/course/1")
                self.assertEqual(client.sent, [("GET", "https://connectapi.garmin.com/course-service/course/1")])

    def test_guard_and_tracing_stack_once_in_either_order(self):
        launch = load_launch(self, Stubs().modules)
        for label, client_class, _ in self.LAYOUTS:
            for order in ("guard first", "tracing first"):
                with self.subTest(layout=label, order=order):
                    self.use(client_class)
                    steps = [launch._install_path_guard, launch._trace_garmin_requests]
                    if order == "tracing first":
                        steps.reverse()
                    for step in steps * 3:
                        step()
                    kinds, fn = [], vars(client_class)["_run_request"]
                    while getattr(fn, "__wrapped__", None) is not None:
                        kinds.append(
                            "guard"
                            if getattr(fn, "_coach_path_guard", False)
                            else "trace"
                            if getattr(fn, "_coach_traced", False)
                            else "other"
                        )
                        fn = fn.__wrapped__
                    self.assertEqual(sorted(kinds), ["guard", "trace"])
                    launch._check_path_guard_hook()
                    with self.assertRaises(garmin_paths.GarminPathRefused):
                        client_class().connectapi("a/../b")
                    without_request_hooks(self, client_class)
                    self.assertFalse(garmin_paths.path_guard_installed(client_class._run_request))

    def test_a_layout_that_moved_the_url_or_the_calls_fails_the_check(self):
        self.use(_MixinClient)
        garmin_paths.check_path_guard_hook()
        broken = (
            ("_resolve_url", lambda self, path: "https://connectapi.garmin.com/" + path),  # no lstrip of the path
            ("_api_call", lambda self, method, path, **kwargs: self.session.request(method, path)),
            ("download", lambda self, path, **kwargs: self.session.get(path)),
            ("_run_request", lambda self, method, url, **kwargs: None),
        )
        for name, replacement in broken:
            with self.subTest(name=name), mock.patch.object(_TransportMixin, name, replacement):
                with self.assertRaisesRegex(RuntimeError, "path guard needs a new hook"):
                    garmin_paths.check_path_guard_hook()
                with self.assertRaisesRegex(RuntimeError, "path guard needs a new hook"):
                    garmin_paths.install_path_guard()
        self.assertNotIn("_run_request", vars(_MixinClient))  # a failed check installs nothing
        with mock.patch.object(_GarminBase, "connectapi", lambda self, path, **kwargs: self.http.get(path)):
            with self.assertRaisesRegex(RuntimeError, "path guard needs a new hook"):
                garmin_paths.check_path_guard_hook()
        garmin_paths.check_path_guard_hook()


# Characters that make paths interesting to the guard: separators, dots, the refused parts, whitespace, a
# letter (Í), a combining accent, and lookalikes of "." and "/".
PATHISH = list("ab1Z/.-_?=&%#\\: \t\n") + ["\u00cd", "\u0301", "\uff0e", "\uff0f", "\u2024", "\x7f", "\u00a0", "\u200b"]
GARMIN_HOST = "connectapi.garmin.com"


@unittest.skipUnless(HAVE_HYPOTHESIS, "needs hypothesis")
class PathGuardProperties(unittest.TestCase):
    """Property-based tests of the path guard and the argument checks (garmin_paths, which launch.py
    re-exports): generated paths and arguments instead of the fixed lists above."""

    def check(self, strategy, prop, examples=300):
        """Run `prop` on `strategy`'s examples: derandomized, so a CI run is repeatable, and with no example
        database (Hypothesis still caches Unicode tables in a git-ignored .hypothesis/ folder)."""
        from hypothesis import given, settings

        settings(max_examples=examples, deadline=None, database=None, derandomize=True)(given(strategy)(prop))()

    def strategies(self):
        from hypothesis import strategies as st

        return st

    def plain_routes(self):
        """Routes garminconnect builds: segments of letters, digits, "-" and "_" (some with a display name:
        letters and spaces), joined by single slashes, with or without a leading one."""
        st = self.strategies()
        word = st.from_regex(r"[A-Za-z0-9_-]{1,20}", fullmatch=True)
        name = st.text(alphabet=st.characters(categories=("Lu", "Ll", "Lo")), min_size=1, max_size=10)
        segment = st.one_of(word, st.builds(lambda a, b: f"{a} {b}", name, name), name)
        return st.builds(
            lambda lead, parts: lead + "/".join(parts),
            st.sampled_from(("", "/")),
            st.lists(segment, min_size=1, max_size=8),
        )

    def pathish(self):
        st = self.strategies()
        return st.one_of(st.text(alphabet=st.sampled_from(PATHISH), max_size=40), self.plain_routes(), st.text())

    def test_plain_routes_pass_and_a_query_never_does(self):
        st = self.strategies()
        value = st.from_regex(r"[A-Za-z0-9_.:-]{1,64}", fullmatch=True)
        name = st.sampled_from(
            ("sport", "aggregation", "aggregationStrategy", "calendarDate", "userProfilePk", "start", "limit", "x")
        )
        pair = st.builds(lambda n, v: f"{n}={v}", name, value)
        query = st.one_of(st.just(""), st.lists(pair, min_size=0, max_size=4).map(lambda ps: "?" + "&".join(ps)))

        def prop(route, query):
            path = route + query
            if query:  # even the names garminconnect 0.3.2 wrote into its own paths
                self.assertFalse(garmin_paths.garmin_path_ok(path), path)
                return
            self.assertTrue(garmin_paths.garmin_path_ok(path), path)
            garmin_paths.check_garmin_path(path)

        self.check(st.tuples(self.plain_routes(), query), lambda args: prop(*args))

    def test_a_percent_encoded_route_is_judged_as_the_route_it_stands_for(self):
        """garminconnect 0.3.10 and later quote() the display name before it enters a path: whatever the guard
        says about a route, it says about the same route with any of its characters percent-encoded (a slash
        excepted: an escaped slash is always refused)."""
        import urllib.parse

        st = self.strategies()

        def encode(route, picks):
            out = []
            for i, ch in enumerate(route):
                if ch != "/" and picks[i % len(picks)]:
                    out.append("".join(f"%{byte:02X}" for byte in ch.encode("utf-8", "surrogatepass")))
                else:
                    out.append(ch)
            return "".join(out)

        def prop(args):
            route, picks = args
            if "%" in route:
                return
            try:
                route.encode("utf-8")
            except UnicodeEncodeError:  # a lone surrogate has no UTF-8 form
                return
            encoded = encode(route, picks)
            self.assertEqual(urllib.parse.unquote(encoded, errors="strict"), route)
            self.assertEqual(garmin_paths.garmin_path_ok(encoded), garmin_paths.garmin_path_ok(route), (route, encoded))
            if "/" in route:
                hidden = route.replace("/", "%2F", 1)
                self.assertFalse(garmin_paths.garmin_path_ok(hidden), hidden)

        self.check(st.tuples(self.pathish(), st.lists(st.booleans(), min_size=1, max_size=7)), prop, examples=600)

    def test_a_refused_part_anywhere_refuses_the_path(self):
        st = self.strategies()
        bad = st.sampled_from(garmin_paths._PATH_REFUSED_PARTS)

        def prop(args):
            before, part, after = args
            path = before + part + after
            self.assertFalse(garmin_paths.garmin_path_ok(path), path)
            with self.assertRaises(garmin_paths.GarminPathRefused):
                garmin_paths.check_garmin_path(path)

        self.check(st.tuples(self.pathish(), bad, self.pathish()), prop)

    def test_a_dot_segment_anywhere_refuses_the_path(self):
        st = self.strategies()

        def prop(args):
            route, index, dot = args
            parts = route.split("/")
            parts.insert(index % (len(parts) + 1), dot)
            path = "/".join(parts)
            self.assertFalse(garmin_paths.garmin_path_ok(path), path)

        self.check(st.tuples(self.plain_routes(), st.integers(0, 20), st.sampled_from((".", ".."))), prop)

    def test_a_control_or_lookalike_character_refuses_the_path(self):
        st = self.strategies()
        odd = st.one_of(
            st.characters(categories=("Cc", "Cf", "Zl", "Zp")),
            st.sampled_from(("\t", "\n", "\u00a0", "\u2007", "\uff0e", "\uff0f", "\u2024", "\u2215")),
        )

        def prop(args):
            route, index, ch = args
            index %= len(route) + 1
            path = route[:index] + ch + route[index:]
            self.assertFalse(garmin_paths.garmin_path_ok(path), repr(path))

        self.check(st.tuples(self.plain_routes(), st.integers(0, 200), odd), prop)

    def test_an_accepted_path_keeps_the_url_garminconnect_builds(self):
        """The property the guard exists for: whatever path passes, the URL garminconnect builds from it
        (f"{connectapi}/{path.lstrip('/')}") keeps Garmin's host, has no query, no fragment and no dot segment,
        and after requests prepares it (percent-encoding, urllib3's dot-segment removal) names the same route,
        also when some of its characters arrive percent-encoded."""
        import urllib.parse

        try:
            from requests.models import PreparedRequest
        except ImportError:  # the check below then runs without requests' own preparation
            PreparedRequest = None

        def prop(path):
            ok = garmin_paths.garmin_path_ok(path)
            self.assertIsInstance(ok, bool)
            if not ok:
                return
            url = f"https://{GARMIN_HOST}/{path.lstrip('/')}"
            parts = urllib.parse.urlsplit(url)
            self.assertEqual(
                (parts.scheme, parts.netloc, parts.fragment, parts.query), ("https", GARMIN_HOST, "", ""), repr(path)
            )
            self.assertEqual(parts.path, "/" + path.lstrip("/"), repr(path))
            # The route the path names once its escapes are read (a percent-encoded display name).
            route = urllib.parse.unquote(path, errors="strict").lstrip("/")
            self.assertFalse({".", ".."} & set(route.split("/")), repr(path))
            self.assertNotIn("", route.split("/")[:-1], repr(path))
            self.assertEqual(route.count("/"), path.lstrip("/").count("/"), repr(path))  # no hidden slash
            if PreparedRequest is not None:
                prepared = PreparedRequest()
                prepared.prepare_url(url, None)
                sent = urllib.parse.urlsplit(prepared.url)
                self.assertEqual((sent.netloc, sent.query, sent.fragment), (GARMIN_HOST, "", ""), repr(path))
                self.assertEqual(urllib.parse.unquote(sent.path), "/" + route, repr(path))

        def escaped(path):
            """Some characters of `path` percent-encoded, as garminconnect's quote() of a display name does."""
            return "".join(f"%{ord(ch):02X}" if ch in " @.ab" and i % 3 == 0 else ch for i, ch in enumerate(path))

        self.check(self.pathish(), prop, examples=600)
        self.check(self.pathish().map(escaped), prop, examples=600)
        self.check(self.pathish(), prop, examples=600)

    def test_never_raises_and_check_agrees_for_any_value(self):
        st = self.strategies()
        values = st.one_of(
            self.pathish(),
            st.binary(max_size=20),
            st.integers(),
            st.none(),
            st.floats(),
            st.lists(st.text(max_size=5), max_size=3),
        )

        def prop(value):
            ok = garmin_paths.garmin_path_ok(value)
            self.assertIsInstance(ok, bool)
            if ok:
                self.assertIsInstance(value, str)
                garmin_paths.check_garmin_path(value)
            else:
                with self.assertRaises(garmin_paths.GarminPathRefused) as cm:
                    garmin_paths.check_garmin_path(value)
                self.assertEqual(str(cm.exception), garmin_paths.PATH_REFUSED_TEXT)  # never the path itself

        self.check(values, prop)

    def test_the_guarded_run_request_calls_garmin_only_for_accepted_paths(self):
        calls = []

        def original(client, method, path, *args, **kwargs):
            calls.append((client, method, path, args, kwargs))
            return "answer"

        guarded = garmin_paths.path_guarded_run_request(original)
        self.assertTrue(garmin_paths.path_guard_installed(guarded))
        self.assertFalse(garmin_paths.path_guard_installed(original))
        client = object()
        params = {"q": "../x?%#"}  # params= is not part of the path and passes untouched

        def prop(path):
            calls.clear()
            if garmin_paths.garmin_path_ok(path):
                self.assertEqual(guarded(client, "GET", path, "connectapi", params=params), "answer")
                self.assertEqual(calls, [(client, "GET", path, ("connectapi",), {"params": params})])
            else:
                with self.assertRaises(garmin_paths.GarminPathRefused):
                    guarded(client, "GET", path, params=params)
                self.assertEqual(calls, [])

        self.check(self.pathish(), prop)

    def test_accepted_arguments_build_paths_the_guard_accepts(self):
        """refused_argument() and the path guard agree: a workout id or date the argument check lets through
        builds an upstream path the guard lets through too, and ids out of range are refused."""
        st = self.strategies()
        uuid = st.uuids().map(str)
        ids = st.one_of(
            st.integers(),
            st.integers(1, garmin_paths._ID_MAX).map(str),
            uuid,
            uuid.map(str.upper),
            self.pathish(),
            st.booleans(),
            st.floats(),
        )
        dates = st.one_of(st.dates().map(lambda d: d.isoformat()), self.pathish(), st.integers())

        def id_prop(value):
            refused = garmin_paths.refused_argument("get_workout_by_id", {"workout_id": value})
            if isinstance(value, int) and not isinstance(value, bool):
                self.assertEqual(refused is None, 0 < value <= garmin_paths._ID_MAX, value)
            if refused is None:
                kind = "fbt-adaptive" if "-" in str(value) else "workout"
                self.assertTrue(garmin_paths.garmin_path_ok(f"workout-service/{kind}/{value}"), repr(value))
            else:
                self.assertEqual(refused, ("workout_id", tool_errors.GENERIC_DETAIL))

        def date_prop(value):
            refused = garmin_paths.refused_argument("get_vo2max_trend", {"start_date": value, "end_date": value})
            if refused is None:
                path = f"metrics-service/metrics/maxmet/daily/{value}/{value}"
                self.assertTrue(garmin_paths.garmin_path_ok(path), repr(value))
            else:
                self.assertEqual(refused, ("start_date", tool_errors.DATE_DETAIL))

        self.check(ids, id_prop)
        self.check(dates, date_prop)


if __name__ == "__main__":
    unittest.main()
