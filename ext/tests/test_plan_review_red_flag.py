"""Tests for plan_review_week on a day a red flag was logged (1.4.6): it says red_flag_note and offers no swap for today.

    cd ext && python3 -m unittest discover -s tests -t tests -p test_plan_review_red_flag.py

Standard library only. A module of its own: test_plan_review_tools.py is over the line limit.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import unittest
from unittest import mock

import daily_status as ds
import plan_review as pr
import plan_review_tools as prt
import test_plan_review as runs
import test_plan_review_sports as sports
import test_plan_review_tools as cases

NOTE = ds.RED_FLAG_DAY_EN["pain",]


class RedFlagDay(unittest.TestCase):
    """The threshold day of test_plan_review_tools.RedDay (2027-12-14), through plan_review_week."""

    def setUp(self):
        self.flow = flow = cases.RedDay("test_apply_eases_only_todays_workout")
        flow.setUp()
        self.addCleanup(flow.doCleanups)
        flow._quiet_feedback()
        flow.today = dt.date(2027, 12, 14)
        flow.clock.advance(days=8)

    def review(self, level):
        self.flow.level = level
        return self.flow.review(week_start="2027-11-29")

    def test_no_swap_and_the_note(self):
        before = self.review(("red", ("rest",)))  # red by its data: the swap, and nothing new in the answer
        self.assertEqual([c["rule"] for c in before["changes"]], ["A8"])
        self.assertNotIn("red_flag_note", before)
        self.assertNotIn(prt.NOTE_RED_FLAG, before["note"])
        out = self.review(("red", ("rest",), NOTE))  # logged later that day: the stored proposal goes too
        self.assertEqual((out["red_flag_note"], out["changes"]), (NOTE, []))
        self.assertIn(prt.NOTE_RED_FLAG, out["note"])
        self.assertIsNone(out["apply"]["token"])
        self.assertEqual((out["metrics"]["today_level"], out["metrics"]["today_caps"]), ("red", ["rest"]))
        self.assertEqual(out["rules_version"], before["rules_version"])
        self.assertLess(list(out).index("red_flag_note"), list(out).index("changes"))


class Reader(unittest.TestCase):
    def test_the_default_reader_hands_the_note_on(self):
        async def build(client, date):
            return {"level": "red", "red_flag_note": NOTE, "caps": [{"cap": "rest", "source": ds.RED_FLAG_LOGGED}]}

        with mock.patch.object(prt.ds, "build_daily_status", build):
            got = asyncio.run(prt.default_daily_level(object(), dt.date(2027, 12, 14)))
        self.assertEqual(got, ("red", ("rest",), NOTE))
        self.assertEqual((prt.daily_today_of(got), prt.red_flag_note_of(got)), (("red", ("rest",)), NOTE))
        for other in (("red", ("rest",)), "red", None, ("red", (), None)):
            self.assertIsNone(prt.red_flag_note_of(other))


class EverySport(unittest.TestCase):
    """A run, a ride and a swim of today: A8 as before without a red flag, nothing with one."""

    CASES = (
        (runs.Review, "test_a8_red_day_with_quality_today"),
        (sports.SportReview, "test_a8_red_day_with_quality_today"),
        (sports.SwimReview, "test_a8_red_day_with_quality_today"),
    )

    def test_a8_is_silent(self):
        for cls, name in self.CASES:
            with self.subTest(cls=cls.__name__):
                case = cls(name)
                case.setUp()
                self.addCleanup(case.doCleanups)
                swaps = 0
                for n in range(7):  # the quality day and the long run's
                    case.today = runs.NEXT + dt.timedelta(days=n)
                    health = pr.Health(today_level="red", today_caps=("rest",))
                    plain = [c for c in case.review(health=health)["changes"] if c["rule"] == "A8"]
                    swaps += len(plain)
                    out = case.review(health=dataclasses.replace(health, red_flag=True))
                    self.assertEqual([c for c in out["changes"] if c["rule"] == "A8"], [])
                self.assertGreater(swaps, 0)


if __name__ == "__main__":
    unittest.main()
