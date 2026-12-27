"""A local install with an empty or mistyped REPORT_TZ (1.4.8): the tools that need the day say what to set, in place
of an internal error; a hosted server, which refuses to start without a good one, keeps the internal text."""

from __future__ import annotations

import os
import unittest
from unittest import mock

import status_common as sc
import tool_errors as te

from test_launch_support import HAVE_UPSTREAM, Stubs, captured_records, load_launch


def failure_text(value):
    with mock.patch.dict(os.environ, {"REPORT_TZ": value}):
        try:
            sc.zone()
        except sc.BadArgument as exc:
            return f"Error: {exc}"
    raise AssertionError("the zone was accepted")


class Text(unittest.TestCase):
    def setUp(self):
        self.addCleanup(te.use_local_texts, te._LOCAL["on"])
        te.use_local_texts(True)

    def test_both_failures_get_the_text_and_nothing_else_does(self):
        for value in ("", "  ", "Asia/Jeruslem"):
            for text in (failure_text(value), failure_text(value).removeprefix("Error: ")):
                got = te.local_time_zone_text(text)
                self.assertIn("set REPORT_TZ", got)
                self.assertNotIn("Jeruslem", got)
                self.assertTrue(got.isascii() and got.isprintable() and len(got) <= 300, len(got))
        self.assertIsNotNone(te.local_time_zone_text("Error: Invalid input: REPORT_TZ is not set: x"))
        for text in (None, 7, "", "Error: boom", "Error: the note says REPORT_TZ is not set"):
            self.assertIsNone(te.local_time_zone_text(text))

    def test_a_hosted_server_keeps_its_text(self):
        te.use_local_texts(False)
        self.assertIsNone(te.local_time_zone_text(failure_text("")))


class CheckinTools(unittest.TestCase):
    def test_a_bad_zone_is_not_the_databases_failure(self):
        import checkin_tools

        svc = checkin_tools.CheckinService.__new__(checkin_tools.CheckinService)
        self.assertTrue(
            svc._failure_text("get_checkins", sc.BadArgument("REPORT_TZ is not set: x"), None).startswith(
                "Error: REPORT_TZ is not set"
            )
        )


@unittest.skipUnless(HAVE_UPSTREAM, "needs upstream garmin_mcp on mcp 2.x")
class Answer(unittest.TestCase):
    def test_the_tool_answer(self):
        launch = load_launch(self, Stubs().modules)
        self.addCleanup(te.use_local_texts, te._LOCAL["on"])
        for local, words in ((True, "Time zone in the extension's settings"), (False, "Internal server error (ref ")):
            te.use_local_texts(local)
            with captured_records():
                result = launch._failure("get_daily_status", te.INTERNAL, None, failure_text("Asia/Jeruslem"))
            self.assertIn(words, result.content[0].text)
            self.assertTrue(result.is_error)


if __name__ == "__main__":
    unittest.main()
