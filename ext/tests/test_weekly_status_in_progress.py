"""Tests for weekly_status: "week_in_progress" (1.4.5), the mark of a week that is not over. Apart from
test_weekly_status.py, which is over the line limit."""

from __future__ import annotations

import datetime as dt
import json
import unittest

import test_weekly_status as tws
import weekly_status as ws

# test_weekly_status.NOW: Sunday 8 March 2026, 06:30 in Athens.
MARK = "week_in_progress"


class WeekInProgress(unittest.TestCase):
    def test_a_week_that_is_over_has_no_mark(self):
        for end in ("", "2026-03-07", "2026-02-21"):  # empty: yesterday
            with self.subTest(end=end):
                out = tws.build(end_date=end, text_format="markdown")
                self.assertNotIn(MARK, out)
                self.assertNotIn("Week in progress", out["text"])

    def test_the_days_that_are_over(self):
        for end, over in (("2026-03-08", 6), ("2026-03-11", 3), ("2026-03-14", 0), ("2026-04-04", 0)):
            with self.subTest(end=end):
                out = tws.build(end_date=end, text_format="markdown")
                self.assertEqual(out[MARK], {"days": 7, "days_elapsed": over, "note_en": ws.IN_PROGRESS_EN})
                self.assertEqual(list(out)[list(out).index("end") + 1], MARK)
                line = f"Week in progress: {over} of 7 days are over, so totals and changes are not a full week's"
                self.assertIn(line, out["text"].replace("\\", ""))
                self.assertLessEqual(ws.sc.word_count(out["text"]), ws.MAX_WORDS)

    def test_the_mark_changes_nothing_else(self):
        # The same week read during it and after it: the same flags, level and numbers but the plan's, which
        # count the workouts due by today.
        client = tws.FakeClient()
        during = tws.build(client, end_date="2026-03-08")
        with tws.mock.patch.object(tws, "NOW", tws.NOW + dt.timedelta(days=1)):
            after = tws.build(client, end_date="2026-03-08")
        self.assertNotIn(MARK, after)
        for key in ("level", "flags", "volume", "sleep", "hrv", "load", "missing", "rules_version"):
            self.assertEqual(json.dumps(during[key]), json.dumps(after[key]), key)

    def test_the_description_names_it(self):
        found = {}

        class App:
            def tool(self, **_kw):
                return lambda fn: found.setdefault(fn.__name__, fn)

        ws.register_tools(App(), lambda: None)
        self.assertIn(MARK, found["get_weekly_status"].__doc__)


if __name__ == "__main__":
    unittest.main()
