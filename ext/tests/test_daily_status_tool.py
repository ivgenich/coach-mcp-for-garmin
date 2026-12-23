"""Tests for daily_status: the public API, the tool and its loop, a failed first call, key mode and the self-check."""

from __future__ import annotations

import asyncio
import importlib.metadata
import importlib.util
import json
import logging
import os
import time
import unittest
from unittest import mock

from test_daily_status_support import (
    DAILY_KEYS,
    DAY,
    FakeClient,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
    HAVE_UPSTREAM,
    KeyModeClient,
    TZ_NAME,
    build,
    run,
    setUpModule as setUpModule,
    tearDownModule as tearDownModule,
)

import mcp2_compat
import daily_status as ds
import status_common as sc
import tool_errors


class GarminConnectAuthenticationError(Exception):
    __module__ = "garminconnect.exceptions"


HINT = "Garmin Connect may be unreachable; check your network connection or try again later."
PENDING_LOGIN = "Garmin login failed. Run 'garmin-mcp-auth' to authenticate, then restart the server."
LOGIN_WAIT = (
    "Garmin login did not finish within 90s. Run 'garmin-mcp-auth' to verify your credentials, then restart the server."
)


class ProxyClient:
    """Like upstream's proxy over the pending login (UP/__init__.py:381-398): every attribute is looked up on the
    wrapped client, and the lookup itself raises while the login failed (a fresh copy of the stored login error
    each time)."""

    def __init__(self, inner, lookup_error=None):
        self._inner, self._lookup_error = inner, lookup_error

    def __getattr__(self, name):
        if self._lookup_error is not None:
            raise self._lookup_error()
        return getattr(self._inner, name)


class FailedFirstCall(unittest.TestCase):
    """A systemic failure of the serial first call ends the report; anything else keeps the JSON."""

    SYSTEMIC = (
        (lambda: RuntimeError(PENDING_LOGIN), "Garmin login missing or expired"),
        (lambda: RuntimeError(LOGIN_WAIT), "Garmin login missing or expired"),
        (
            lambda: GarminConnectAuthenticationError("Garmin authentication failed: API Error 401 - Unauthorized"),
            "Garmin login missing or expired",
        ),
        (
            lambda: GarminConnectTooManyRequestsError("Garmin rate limit hit: Too many requests (429). Wait."),
            "Garmin rate limit",
        ),
        (
            lambda: TimeoutError("Garmin request 'get_stats' did not return within 90s and was abandoned"),
            "Garmin Connect did not answer",
        ),
        (
            lambda: GarminConnectConnectionError(
                "Garmin Connect request failed: Connection error: Max retries exceeded "
                f"with url: /x (Caused by NameResolutionError). {HINT}"
            ),
            "Garmin Connect did not answer",
        ),
    )
    NOT_FOUND = (
        lambda: GarminConnectConnectionError(
            "Garmin Connect request failed: API Error 404 - {'error': 'Not Found', "
            f"'traceId': '7c4291e0b5aa3f10'}}. {HINT}"
        ),
        lambda: GarminConnectConnectionError(
            "Garmin Connect request failed: API Error 404 - <html><body>404 Not "
            f"Found, request 4290 timeout</body></html>. {HINT}"
        ),
    )
    FIRST = ((False, "stats", f"stats:{DAY}"), (True, "sleep", f"sleep:{DAY}"))

    def test_systemic_first_failure_raises(self):
        for probe, _, key in self.FIRST:
            for make, phrase in self.SYSTEMIC:
                exc = make()
                with self.subTest(probe=probe, exc=type(exc).__name__):
                    client = FakeClient(fail={key: exc})
                    with self.assertRaises(sc.SystemicFailure) as ctx:
                        build(client, probe=probe)
                    self.assertEqual(str(ctx.exception), phrase)
                    self.assertEqual(client.calls, [key])

    def test_own_timeout_of_the_first_call_raises(self):
        for probe, _, key in self.FIRST:
            with self.subTest(probe=probe):
                client = FakeClient(slow={key: 0.6})
                timeout = mock.patch("daily_status.report.CALL_TIMEOUT_S", 0.2)
                with timeout, self.assertRaises(sc.SystemicFailure) as ctx:
                    build(client, probe=probe)
                self.assertTrue(str(ctx.exception).startswith("timeout after "), str(ctx.exception))
                self.assertEqual(client.calls, [key])

    def test_first_call_404_keeps_the_json(self):
        # A 404 body holding "429" (a trace id) or "timeout" is still no data, never a systemic failure.
        for probe, first, key in self.FIRST:
            for make in self.NOT_FOUND:
                with self.subTest(probe=probe, body=str(make())[:70]):
                    client = FakeClient(fail={key: make()})
                    out = build(client, probe=probe)
                    self.assertEqual(out["sources"][first]["error"], "no data from Garmin")
                    self.assertGreater(len(client.calls), 1)

    def test_a_failed_login_raised_by_the_lookup_keeps_its_group(self):
        # Upstream's proxy raises the stored login error when a method is looked up; the report looks methods up
        # inside the worker thread, so that error reaches status_common with its own type and text.
        cases = (
            (lambda: RuntimeError(LOGIN_WAIT), "Garmin login missing or expired"),
            (lambda: GarminConnectTooManyRequestsError("Too many requests (429)"), "Garmin rate limit"),
            (
                lambda: GarminConnectConnectionError("Connection error: Max retries exceeded with url: /x"),
                "Garmin Connect did not answer",
            ),
        )
        for probe, _, _ in self.FIRST:
            for make, phrase in cases:
                with self.subTest(probe=probe, phrase=phrase):
                    inner = FakeClient()
                    with self.assertRaises(sc.SystemicFailure) as ctx:
                        build(ProxyClient(inner, lookup_error=make), probe=probe)
                    self.assertEqual(str(ctx.exception), phrase)
                    self.assertEqual(inner.calls, [])


PROBE_KEYS = frozenset(
    {"kind", "date", "generated_at", "tz", "sleep_synced", "sleep_end_local", "readiness_ready", "sources"}
)
RECOVERY_KEYS = frozenset(
    {
        "sleep_hours",
        "sleep_hhmm",
        "sleep_hours_prev",
        "sleep_score",
        "rem_min",
        "deep_min",
        "awake_min",
        "sleep_end_local",
        "hrv",
        "hrv_7d",
        "hrv_delta",
        "hrv_status",
        "hrv_range",
        "rhr",
        "rhr_7d",
        "rhr_delta",
        "readiness",
        "readiness_level",
        "readiness_at",
        "readiness_context",
        "readiness_latest",
        "recovery_hours",
        "recovery_hours_at",
        "body_battery",
        "body_battery_wake",
        "stress_avg",
        "spo2_avg",
        "spo2_min",
        "resp_sleep_avg",
    }
)
LOAD_KEYS = frozenset({"acute", "chronic", "acwr", "acwr_status", "acwr_percent", "readiness_acute_load", "yesterday"})
WORKOUT_KEYS = frozenset(
    {"name", "sport", "km", "minutes", "class", "hard", "long", "structured", "reason", "completed"}
)
SOURCE_KEYS = frozenset({"ok", "fetched_at", "ms"})  # plus "error" when ok is false


class PublicApi(unittest.TestCase):
    def assert_sources(self, out):
        for name, meta in out["sources"].items():
            expected = SOURCE_KEYS if meta["ok"] else SOURCE_KEYS | {"error"}
            self.assertEqual(set(meta), expected, name)

    def test_daily_key_sets(self):
        self.assertEqual(ds.RULES_VERSION, 5)
        out = build()
        self.assertEqual(set(out), DAILY_KEYS)
        self.assertEqual(out["rules_version"], 5)
        self.assertEqual(set(out["recovery"]), RECOVERY_KEYS)
        self.assertEqual(set(out["load"]), LOAD_KEYS)
        for workout in out["today"] + out["tomorrow"]:
            self.assertEqual(set(workout), WORKOUT_KEYS)
        self.assert_sources(out)
        self.assertEqual(set(build(include_sources=True)), DAILY_KEYS | {"debug"})
        self.assertEqual(set(build(text_format="markdown")), DAILY_KEYS | {"text"})

    def test_probe_key_sets(self):
        out = build(probe=True)
        self.assertEqual(set(out), PROBE_KEYS)
        self.assert_sources(out)
        self.assertEqual(
            set(build(probe=True, include_sources=True, text_format="markdown")), PROBE_KEYS | {"debug", "text"}
        )

    def test_failed_sources_keep_their_keys(self):
        client = FakeClient(fail={f"hrv:{DAY}": RuntimeError("no hrv"), f"stats:{DAY}": ValueError("boom")})
        out = build(client)
        self.assertEqual(set(out), DAILY_KEYS)
        self.assertFalse(out["sources"]["hrv"]["ok"])
        self.assert_sources(out)


# --- the registered tool ------------------------------------------------------


class Tool(unittest.TestCase):
    def setUp(self):
        self.tools = {}
        test = self

        class App:
            def tool(self, *args, **kwargs):
                def deco(fn):
                    test.tools[fn.__name__] = fn
                    return fn

                return deco

        self.client = FakeClient()
        self.app = App()
        self.assertIs(ds.register_tools(self.app, lambda: self.client), self.app)
        # The tool reads REPORT_TZ (required, no default): set it explicitly.
        env = mock.patch.dict(os.environ, {"REPORT_TZ": TZ_NAME})
        env.start()
        self.addCleanup(env.stop)

    def call(self, **kw):
        return run(self.tools["get_daily_status"](**kw))

    def test_unset_or_bad_report_tz_is_error_text(self):
        # No default zone: an unset REPORT_TZ is a clear error, not a crash or a guess.
        with mock.patch.dict(os.environ, {}, clear=True):
            out = self.call(date=DAY)
        self.assertTrue(out.startswith("Error: REPORT_TZ is not set"), out)
        with mock.patch.dict(os.environ, {"REPORT_TZ": "Mars/Base"}):
            out = self.call(date=DAY)
        self.assertTrue(out.startswith("Error: REPORT_TZ: unknown time zone 'Mars/Base'"), out)
        self.assertEqual(self.client.calls, [])

    def test_bad_date_and_format_are_error_text(self):
        for kw in ({"date": "2026-13-01"}, {"date": "yesterday"}, {"text_format": "html"}, {"text_format": "telegram"}):
            with self.subTest(**kw):
                self.assertTrue(self.call(**kw).startswith("Error: "))
        self.assertEqual(self.client.calls, [])

    def test_dates_at_the_ends_of_the_calendar_are_bad_input(self):
        # The full status reads the day before and after the date (and two more days of HRV), and date
        # arithmetic past year 1 or 9999 raised OverflowError, answered as an internal error. Such a date is now a
        # bad argument with the date detail, full and probe alike, and no Garmin call is made.
        for value in ("0001-01-01", "0001-01-02", "9999-12-31"):
            for probe in (False, True):
                with self.subTest(date=value, probe=probe):
                    self.client = FakeClient()
                    out = self.call(date=value, probe=probe)
                    self.assertEqual(
                        out, f"Error: date must be YYYY-MM-DD between 0002-01-01 and 9998-12-31, got '{value}'"
                    )
                    self.assertEqual(tool_errors.classify_text(out), (tool_errors.BAD_INPUT, tool_errors.DATE_DETAIL))
                    self.assertEqual(self.client.calls, [])
        for value in ("0002-01-01", "9998-12-31"):  # the first and last date the tool accepts
            with self.subTest(date=value):
                self.client = FakeClient()
                res = json.loads(self.call(date=value))
                self.assertEqual((res["kind"], res["date"]), ("daily_status", value))

    def test_valid_call_returns_compact_json(self):
        out = self.call(date=DAY, text_format="markdown")
        self.assertNotIn("\n", out)
        res = json.loads(out)
        self.assertEqual((res["kind"], res["date"]), ("daily_status", DAY))
        self.assertTrue(res["text"].startswith("**Daily status, "), res["text"][:40])
        # Not "today" for the server clock, so no elapsed time is subtracted.
        self.assertEqual(res["recovery"]["recovery_hours"], 9.0)

    def test_probe_call(self):
        res = json.loads(self.call(date=DAY, probe=True))
        self.assertEqual((res["kind"], res["sleep_synced"]), ("daily_probe", True))

    def test_docstring_tells_the_model_not_to_recompute(self):
        doc = self.tools["get_daily_status"].__doc__
        for phrase in ("computed on the server", "as given", "null", "probe", "include_sources"):
            self.assertIn(phrase, doc)

    def test_the_served_description_stays_under_2048_characters(self):
        # test_launch.ServedTexts checks the served text in the full leg; this catches it without upstream.
        import inspect

        import server_instructions as si

        doc = inspect.cleandoc(self.tools["get_daily_status"].__doc__).rstrip()
        self.assertIn("get_daily_status", si.FREE_TEXT_TOOLS)
        self.assertLessEqual(len(doc) + 2 + len(si.FREE_TEXT_NOTE), 2048)

    def test_docstring_starts_with_the_red_flag_note(self):
        # The same words as log_feedback's description starts with (plan_tools.FEEDBACK_DESCRIPTION), wrapped;
        # first (1.3.1), so a client that shows only the start of a description still shows it.
        doc = " ".join(self.tools["get_daily_status"].__doc__.split())
        self.assertTrue(doc.startswith(" ".join(ds.RED_FLAG_NOTE.split()) + " Today's training status"), doc[:80])
        self.assertIn(ds.RED_FLAG_REFERRAL_EN, ds.RED_FLAG_NOTE)
        self.assertTrue(ds.RED_FLAG_NOTE.isascii())
        # A chat report only; logged pain keeps the pain cap's own advice (L30, L31: Zone 2, not a stop).
        self.assertIn("in this chat", ds.RED_FLAG_NOTE)
        self.assertIn("pain_cap's advice", ds.RED_FLAG_NOTE)
        # 1.4.1 (review D4): the sentence word for word, and no cause named, as the Project and the skills say.
        self.assertIn('name no cause and say word for word: "' + ds.RED_FLAG_REFERRAL_EN + '"', ds.RED_FLAG_NOTE)
        # 1.4.5 (evals S17, S18): stored as told, so the server has a red flag to hold before a "pain 0" comes.
        self.assertIn("sentence first, store as told at once", ds.RED_FLAG_LOG)
        # "Gone" is a correction; clear lifts the day's red flag and is for a mistaken entry only.
        self.assertTrue(ds.RED_FLAG_LOG.endswith('"Gone now": correct, never clear.'))
        # 1.4.6 (S16-S18 with the coach Project): at once, since a chat that ends on "shall I?" loses the report.
        self.assertIn("no yes needed", ds.RED_FLAG_LOG)
        # The answer to Claude's own question counts too; pain only mentioned does not.
        self.assertTrue(ds.RED_FLAG_LOG.startswith("Sharp or worsening pain to log or told when you ask: "))

    def test_a_sharp_pain_with_no_effort_goes_to_the_check_in(self):
        """1.4.6: log_feedback refuses a first call without rpe, so both its texts name the tool that takes the pain."""
        import plan_tools as pt

        self.assertIn(
            "Sharp pain, no rpe yet: log_checkin at once if listed, then ask the effort.", pt.FEEDBACK_DESCRIPTION
        )
        self.assertIn("(sharp pain without: log_checkin if listed, then ask)", pt.ACTIVITY_DESCRIPTION)
        self.assertIn("(a mistaken entry only)", pt.FEEDBACK_DESCRIPTION)
        self.assertIn("removes a mistake", pt.ACTIVITY_DESCRIPTION)
        for text in (pt.FEEDBACK_DESCRIPTION, pt.ACTIVITY_DESCRIPTION):
            self.assertLess(len(text), 2048)

    def test_systemic_first_failure_is_error_text(self):
        # The tool answers "Error: <source phrase>" and makes no other Garmin call.
        cases = (
            (lambda: RuntimeError(PENDING_LOGIN), "Error: Garmin login missing or expired"),
            (lambda: GarminConnectTooManyRequestsError("Too many requests (429)"), "Error: Garmin rate limit"),
        )
        for make, expected in cases:
            for probe, first in ((False, f"stats:{DAY}"), (True, f"sleep:{DAY}")):
                with self.subTest(expected=expected, probe=probe):
                    self.client = FakeClient(fail={first: make()})
                    self.assertEqual(self.call(date=DAY, probe=probe), expected)
                    self.assertEqual(self.client.calls, [first])
        self.client = FakeClient(slow={f"stats:{DAY}": 0.6})
        with mock.patch("daily_status.report.CALL_TIMEOUT_S", 0.2):
            out = self.call(date=DAY)
        self.assertTrue(out.startswith("Error: timeout after "), out)
        self.assertEqual(self.client.calls, [f"stats:{DAY}"])

    def test_a_first_call_404_is_still_json(self):
        not_found = GarminConnectConnectionError(
            "Garmin Connect request failed: API Error 404 - {'error': "
            f"'Not Found', 'traceId': '7c4291e0b5aa3f10'}}. {HINT}"
        )
        self.client = FakeClient(fail={f"stats:{DAY}": not_found})
        res = json.loads(self.call(date=DAY))
        self.assertEqual(res["sources"]["stats"]["error"], "no data from Garmin")

    def test_crashes_leave_the_tool(self):
        # A bug is not answered as text. It reaches launch.py's tool-error wrapper, which logs its
        # traceback under a ref; only BadArgument and SystemicFailure become "Error: ..." here.
        with mock.patch("daily_status.report.build_daily_status", side_effect=KeyError("https://x.invalid/u/name")):
            with self.assertRaises(KeyError):
                self.call(date=DAY)
        with mock.patch("daily_status.report.render_text", side_effect=ValueError("Unknown format code 'd'")):
            with self.assertRaises(ValueError) as ctx:
                self.call(date=DAY, text_format="markdown")
        self.assertNotIsInstance(ctx.exception, sc.BadArgument)
        # An int() failure in a value parser (the critic's "²".isdigit() case) is a crash, not bad input.
        with mock.patch("daily_status.extract._pos_int", side_effect=lambda value: int("²")):
            with self.assertRaisesRegex(ValueError, "invalid literal for int"):
                self.call(date=DAY)


def _mcp_major():
    try:
        return importlib.metadata.version("mcp").split(".", 1)[0]
    except importlib.metadata.PackageNotFoundError:
        return None


@unittest.skipUnless(_mcp_major() == "2", "needs mcp 2.x")
class OwnLoop(unittest.TestCase):
    """R6: on the mcp2_compat server, get_daily_status stays off the shared tool loop, where upstream's async
    tools block the loop's thread for each Garmin call. Its per-call timeout and report deadline count only its
    own Garmin time."""

    def setUp(self):
        self.app = mcp2_compat.install().FastMCP("x")
        logging.disable(logging.ERROR)  # the SDK logs every failed call
        self.addCleanup(logging.disable, logging.NOTSET)
        env = mock.patch.dict(os.environ, {"REPORT_TZ": TZ_NAME})
        env.start()
        self.addCleanup(env.stop)

    def run_beside_a_blocking_tool(self, client, arguments):
        """Calls get_daily_status and, once its first Garmin call has started, a tool that blocks the tool
        loop for 1.2 s (as upstream's do). -> (report result, blocking tool result)."""
        from mcp.client import Client

        @self.app.tool()
        async def blocks() -> str:
            time.sleep(1.2)
            return "done"

        ds.register_tools(self.app, lambda: client)

        async def go():
            async with Client(self.app) as mcp_client:
                report = asyncio.ensure_future(mcp_client.call_tool("get_daily_status", arguments))
                for _ in range(500):
                    if client.calls:
                        break
                    await asyncio.sleep(0.01)
                blocked = await mcp_client.call_tool("blocks", {})
                return await report, blocked

        return asyncio.run(go())

    def test_a_tool_blocking_the_tool_loop_does_not_time_the_report_out(self):
        # The first call takes 0.3 s, under its 0.8 s timeout; the other tool blocks the tool loop for 1.2 s
        # meanwhile. On the tool loop the report's timer ran out while that loop was blocked ("Error: timeout
        # after 1s"), although Garmin had answered in time.
        client = FakeClient(slow={f"sleep:{DAY}": 0.3})
        with mock.patch("daily_status.report.CALL_TIMEOUT_S", 0.8):
            report, blocked = self.run_beside_a_blocking_tool(client, {"date": DAY, "probe": True})
        self.assertFalse(blocked.is_error, blocked)
        self.assertFalse(report.is_error, report)
        self.assertTrue(report.content[0].text.startswith("{"), report.content[0].text)
        res = json.loads(report.content[0].text)
        self.assertEqual((res["kind"], res["sleep_synced"]), ("daily_probe", True))
        self.assertTrue(res["sources"]["sleep"]["ok"], res["sources"])
        tool = self.app._tool_manager.get_tool("get_daily_status")
        self.assertIs(getattr(tool.fn, mcp2_compat.TOOL_LOOP_MARKER), False)

    def test_input_schema_is_unchanged(self):
        ds.register_tools(self.app, lambda: FakeClient())
        tool = self.app._tool_manager.get_tool("get_daily_status")
        self.assertEqual(set(tool.parameters["properties"]), {"date", "include_sources", "probe", "text_format"})
        self.assertNotIn("required", tool.parameters)
        self.assertIsNone(tool.context_kwarg)


@unittest.skipUnless(HAVE_UPSTREAM, "needs upstream garmin_mcp")
class SelfCheck(unittest.TestCase):
    def test_passes_with_pinned_upstream(self):
        ds.selfcheck()

    def test_detects_changed_curation(self):
        import garmin_mcp.workouts as workouts

        with mock.patch.object(workouts, "_curate_workout_details", lambda w: {"segments": []}):
            with self.assertRaises(RuntimeError):
                ds.selfcheck()

    def test_detects_changed_lt_speed_unit(self):
        import garmin_mcp.training as training

        with mock.patch.object(training, "_lactate_threshold_speed_mps", lambda v: v):
            with self.assertRaises(RuntimeError):
                ds.selfcheck()


# --- key mode (GARMIN_AUTH=key) -------------------------------------------------

KEY_SKIP = "skipped: " + sc.NOT_WITH_KEY


class KeyMode(unittest.TestCase):
    def test_texts(self):
        self.assertEqual(KEY_SKIP, "skipped: not available with a Garmin Personal API key")
        self.assertTrue(sc.KEY_MODE_NOTE.isascii() and sc.KEY_MODE_NOTE.isprintable())
        self.assertEqual(len(sc.KEY_MODE_NOTE), 181)
        self.assertEqual(ds.KEY_MODE_SKIPS_PROBE, frozenset({"readiness"}))
        self.assertEqual(ds.KEY_MODE_SKIPS_FULL, frozenset({"readiness", "training_status", "schedule"}))

    def test_full_skips_the_sources_and_says_why(self):
        client = KeyModeClient()
        out = build(client, date=DAY, key_mode=True, text_format="markdown")
        for name in ("readiness", "training_status", "schedule"):
            with self.subTest(source=name):
                self.assertEqual(
                    out["sources"][name], {"ok": False, "fetched_at": mock.ANY, "ms": 0, "error": KEY_SKIP}
                )
        for name in ("stats", "sleep", "sleep_prev", "hrv", "activities_prev", "activities_today"):
            with self.subTest(source=name):
                self.assertTrue(out["sources"][name]["ok"], out["sources"][name])
        self.assertFalse(any(k.startswith(("workout_", "lactate", "cycling")) for k in out["sources"]))
        self.assertFalse(
            any(c.startswith(("readiness", "training_status", "schedule", "workout")) for c in client.calls),
            client.calls,
        )
        rec, ld = out["recovery"], out["load"]
        for value in (
            rec["readiness"],
            rec["readiness_level"],
            rec["recovery_hours"],
            ld["acwr"],
            ld["acwr_status"],
            out["today"],
            out["tomorrow"],
        ):
            self.assertIsNone(value)
        for path in ("recovery.readiness", "load.acwr", "today"):
            self.assertIn(path, out["missing"])
        self.assertEqual(out["key_mode_note"], sc.KEY_MODE_NOTE)
        self.assertTrue(out["text"].endswith("\n\n" + sc.KEY_MODE_NOTE), out["text"])
        self.assertLessEqual(sc.word_count(out["text"]), ds.MAX_WORDS)
        self.assertEqual(out["rules_version"], build(date=DAY)["rules_version"])
        # The HRV, resting heart rate and sleep values still come through.
        self.assertIsNotNone(rec["hrv"])
        self.assertIsNotNone(rec["sleep_hours"])

    def test_probe_readiness_is_null_with_its_reason(self):
        client = KeyModeClient()
        out = build(client, date=DAY, probe=True, key_mode=True, text_format="markdown")
        self.assertIsNone(out["readiness_ready"])
        self.assertTrue(out["sleep_synced"])
        self.assertEqual(out["sources"]["readiness"]["error"], KEY_SKIP)
        self.assertEqual(out["key_mode_note"], sc.KEY_MODE_NOTE)
        self.assertIn("- Readiness: not available with a Garmin Personal API key", out["text"])
        self.assertTrue(out["text"].endswith("\n\n" + sc.KEY_MODE_NOTE), out["text"])
        self.assertEqual(client.calls, [f"sleep:{DAY}"])

    def test_full_mode_output_unchanged(self):
        for kw in ({}, {"probe": True}):
            with self.subTest(**kw):
                plain = build(date=DAY, text_format="markdown", **kw)
                explicit = build(date=DAY, text_format="markdown", key_mode=False, **kw)
                self.assertNotIn("key_mode_note", plain)
                for out in (plain, explicit):
                    for src in out["sources"].values():
                        src["fetched_at"], src["ms"] = None, None
                self.assertEqual(sc.compact_json(plain), sc.compact_json(explicit))
                self.assertNotIn(sc.NOT_WITH_KEY, plain["text"])

    def test_bad_date_refusal_is_the_same_in_both_modes(self):
        texts = []
        for key_mode in (False, True):
            with self.assertRaises(sc.BadArgument) as ctx:
                build(KeyModeClient(), date="2026-13-40", key_mode=key_mode)
            texts.append(str(ctx.exception))
        self.assertEqual(texts[0], texts[1])

    def test_systemic_first_failure_still_ends_the_report(self):
        client = KeyModeClient(fail={f"stats:{DAY}": GarminConnectTooManyRequestsError("Too many requests")})
        with self.assertRaises(sc.SystemicFailure):
            build(client, date=DAY, key_mode=True)
        self.assertEqual(client.calls, [f"stats:{DAY}"])

    def test_registered_tool_passes_key_mode(self):
        tools = {}

        class App:
            def tool(self):
                def deco(fn):
                    tools[fn.__name__] = fn
                    return fn

                return deco

        ds.register_tools(App(), lambda: KeyModeClient(), key_mode=True)
        with mock.patch.dict(os.environ, {"REPORT_TZ": TZ_NAME}):
            out = json.loads(run(tools["get_daily_status"](date=DAY)))
        self.assertEqual(out["key_mode_note"], sc.KEY_MODE_NOTE)
