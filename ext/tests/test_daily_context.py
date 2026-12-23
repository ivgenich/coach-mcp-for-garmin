"""Tests for get_daily_status' 1.2.4 answer fields: "in_range" (the rules that had their inputs and fired no
flag) and "plan_context" (where today sits in the tracked plan). Both are answer fields only: every flag,
level and recommendation must be what it was without them. Standard library only:

    cd ext && python3 -m unittest discover -s tests -t tests -p test_daily_context.py -v
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import itertools
import json
import unittest
from unittest import mock

import daily_status as ds
import plan_store as ps
import plan_tracking as tr
from test_daily_status import DAY, FakeClient, build, default_data  # the daily fixtures (synthetic)
from test_deep_tracking_reports import MON, PROFILE, Quiet, build_daily, daily_data, day, entry, session

RULES = tuple(ds.FLAG_LEVELS)
HARD = [{"class": "hard_or_long", "completed": False}]
EASY = [{"class": "easy", "completed": False}]


def recovery(**changes):
    out = {
        "hrv": 60,
        "hrv_7d": 62,
        "hrv_range": {"balanced_low": 50},
        "rhr": 48,
        "rhr_7d": 48,
        "sleep_hours": 7.5,
        "sleep_hours_prev": 7.0,
        "readiness": 70,
        "recovery_hours": 2,
    }
    out.update(changes)
    return out


def load(**changes):
    out = {"acwr": 1.0, "acwr_status": "OPTIMAL"}
    out.update(changes)
    return out


TREND = [(62, 50), (61, 50), (61, 50)]


def rules(rec, ld, today, trend=TREND):
    """(flags, missing) without the list, and (flags, missing, in_range) with it."""
    plain = ds.evaluate_rules(rec, ld, today, trend)
    quiet = []
    with_list = ds.evaluate_rules(rec, ld, today, trend, ds.THRESHOLDS, quiet)
    return plain, with_list, quiet


class InRange(unittest.TestCase):
    def test_a_quiet_day_lists_every_rule_it_checked(self):
        plain, with_list, quiet = rules(recovery(), load(), HARD)
        self.assertEqual(plain, with_list)
        self.assertEqual(plain[0], [])
        self.assertEqual(
            quiet,
            [
                "low_hrv",
                "hrv_low_trend",
                "high_rhr",
                "sleep_debt",
                "short_sleep",
                "low_readiness",
                "load_spike",
                "load_rising",
                "recovery_incomplete",
            ],
        )

    def test_an_easy_day_does_not_check_the_recovery_clock(self):
        _, _, quiet = rules(recovery(recovery_hours=20), load(), EASY)
        self.assertNotIn("recovery_incomplete", quiet)

    def test_a_fired_rule_is_never_in_range(self):
        cases = {
            "low_hrv": recovery(hrv=50),
            "high_rhr": recovery(rhr=54),
            "short_sleep": recovery(sleep_hours=5.5),
            "low_readiness": recovery(readiness=30),
            "recovery_incomplete": recovery(recovery_hours=10),
        }
        for flag, rec in cases.items():
            with self.subTest(flag=flag):
                (flags, _), _, quiet = rules(rec, load(), HARD)
                self.assertIn(flag, [f["id"] for f in flags])
                self.assertNotIn(flag, quiet)

    def test_sleep_debt_takes_short_sleep_out_of_range(self):
        (flags, _), _, quiet = rules(recovery(sleep_hours=5.5, sleep_hours_prev=5.0), load(), HARD)
        self.assertEqual([f["id"] for f in flags], ["sleep_debt"])
        self.assertNotIn("short_sleep", quiet)
        self.assertNotIn("sleep_debt", quiet)
        _, _, quiet = rules(recovery(sleep_hours=5.5, sleep_hours_prev=7.0), load(), HARD)
        self.assertIn("sleep_debt", quiet)
        self.assertNotIn("short_sleep", quiet)

    def test_a_load_spike_says_nothing_about_load_rising(self):
        (flags, _), _, quiet = rules(recovery(), load(acwr_status="HIGH", acwr=1.6), HARD)
        self.assertEqual([f["id"] for f in flags], ["load_spike"])
        self.assertFalse({"load_spike", "load_rising"} & set(quiet))
        # Without Garmin's status the ratio decides both.
        _, _, quiet = rules(recovery(), load(acwr_status=None, acwr=1.4), HARD)
        self.assertIn("load_spike", quiet)
        self.assertNotIn("load_rising", quiet)

    def test_a_missing_input_is_never_in_range(self):
        _, (_, missing, *_), quiet = rules(
            recovery(hrv=None, readiness=None, recovery_hours=None),
            load(acwr=None, acwr_status=None),
            HARD,
            trend=[(62, 50)],
        )
        self.assertEqual(quiet, ["high_rhr", "sleep_debt", "short_sleep"])
        self.assertIn("recovery.hrv", missing)

    def test_flags_and_missing_never_change(self):
        # A grid over every rule's input on both sides of its threshold, null included: the list is an answer
        # field only.
        values = {
            "hrv": (None, 50, 60),
            "rhr": (None, 48, 54),
            "sleep_hours": (None, 5.5, 7.5),
            "sleep_hours_prev": (None, 5.0),
            "readiness": (None, 30, 70),
            "recovery_hours": (None, 2, 10),
        }
        loads = (
            load(),
            load(acwr_status=None, acwr=None),
            load(acwr_status=None, acwr=1.4),
            load(acwr_status="VERY_HIGH", acwr=1.0),
            load(acwr=1.35),
        )
        keys = list(values)
        for combo in itertools.product(*values.values()):
            rec = recovery(**dict(zip(keys, combo)))
            for ld, today, trend in itertools.product(loads, (HARD, EASY, None, []), (TREND, [(40, 50)] * 3)):
                plain, with_list, quiet = rules(copy.deepcopy(rec), ld, today, trend)
                self.assertEqual(plain, with_list)
                fired = {f["id"] for f in plain[0]}
                self.assertFalse(fired & set(quiet), (rec, ld, today))
                self.assertEqual(len(quiet), len(set(quiet)))
                self.assertLessEqual(set(quiet), set(RULES))

    def test_in_the_answer_in_rule_order(self):
        out = build()
        self.assertEqual((out["level"], out["recommendation"]), ("green", "as_planned"))
        self.assertEqual(
            out["in_range"],
            [
                "low_hrv",
                "hrv_low_trend",
                "high_rhr",
                "short_sleep",
                "sleep_debt",
                "low_readiness",
                "load_spike",
                "load_rising",
            ],
        )
        self.assertEqual(list(out).index("in_range"), list(out).index("flags") + 1)

    def test_level_and_recommendation_with_and_without_the_list(self):
        # The fixtures' day and a short-night one: the same level, flags, recommendation and missing when
        # evaluate_rules is called without the list (as before 1.2.4); only in_range (and the count made from it) differs.
        real = ds.evaluate_rules

        def without(recovery, load, today, hrv_trend=None, thresholds=ds.THRESHOLDS, in_range=None):
            return real(recovery, load, today, hrv_trend, thresholds)

        short = default_data()
        short[f"sleep:{DAY}"]["dailySleepDTO"]["sleepTimeSeconds"] = 5 * 3600
        for name, data in (("fixtures", default_data()), ("short night", short)):
            with self.subTest(case=name):
                now = build(FakeClient(copy.deepcopy(data)), text_format="markdown")
                with mock.patch("daily_status.assemble.evaluate_rules", without):
                    before = build(FakeClient(copy.deepcopy(data)), text_format="markdown")
                self.assertEqual(before["in_range"], [])
                self.assertTrue(now["in_range"])
                few = [line for line in before["text"].splitlines() if line.startswith("- Data: only ")]
                before["text"] = before["text"].replace(few[0] + "\n", "")  # that count's line, from an empty list
                strip = ("in_range", "rules_checked", "sources")
                self.assertEqual(
                    {k: v for k, v in now.items() if k not in strip},
                    {k: v for k, v in before.items() if k not in strip},
                )
        self.assertEqual(ds.RULES_VERSION, 5)  # in_range changed no rule; v5 (1.3.0) is the check-in and its caps


def stored(body, sessions):
    """A MemoryPlanStore with `body` (its weeks holding `sessions`) as the account's active plan."""
    store = ps.MemoryPlanStore(clock=lambda: dt.datetime(2026, 11, 1, tzinfo=dt.timezone.utc))
    fp = store.account_fp(str(PROFILE))
    for week in body["weeks"]:
        week["sessions"] = [x for x in sessions if week["start"] <= x["date"] <= week["end"]]
    pid, _, _ = store.save_preview(
        fp,
        None,
        dt.date(2027, 4, 4),
        1,
        {},
        body,
        hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest(),
    )
    store.move_plan(pid, "active")
    return store, fp, pid


def weeks(n=3, phases=(("base", "normal"), ("build", "deload"), ("peak", "normal"))):
    out = []
    for i in range(n):
        start = MON + dt.timedelta(days=7 * i)
        out.append(
            {
                "week": i + 1,
                "start": start.isoformat(),
                "end": (start + dt.timedelta(days=6)).isoformat(),
                "phase": phases[i][0],
                "kind": phases[i][1],
            }
        )
    return out


SESSIONS = [
    session("20261130-run", day(0), role="long", km=14.0, minutes=80),
    session("20261201-run", day(1), role="long", km=14.0, minutes=80),
    session("20261202-run", day(2), role="threshold", km=10.0, minutes=55),
    session("20261208-run", day(8), role="easy"),
]


class PlanContext(Quiet):
    """plan_context end to end: the real plan_tracking on a MemoryPlanStore and get_daily_status."""

    def setUp(self):
        super().setUp()
        body = {
            "weeks": weeks(),
            "race": {"date": "2026-12-20", "distance": "half"},
            "b_races": [{"date": "2026-11-29", "kind": "run"}, {"date": "2026-12-12", "kind": "run"}],
        }
        self.store, self.fp, self.pid = stored(body, SESSIONS)
        self.use(self.store)

    def daily(self, when, entries=()):
        return build_daily(daily_data(when, entries=list(entries)), when=when)

    def test_week_phase_and_races(self):
        self.assertEqual(
            tr.plan_context(self.store, self.fp, day(9)),
            {
                "week": 2,
                "weeks": 3,
                "phase": "build",
                "week_kind": "deload",
                "races": [
                    {"race": "B", "date": "2026-12-12", "days_to": 3, "kind": "run"},
                    {"race": "A", "date": "2026-12-20", "days_to": 11},
                ],
                "last_pain": None,
            },
        )

    def test_a_fitness_plan_says_when_its_block_ends(self):
        store, fp, _ = stored({"weeks": weeks(), "fitness": {"end_date": "2026-12-20"}}, SESSIONS)
        out = tr.plan_context(store, fp, day(2))
        self.assertEqual(
            (out["week"], out["races"], out["block_end"], out["days_to_block_end"]), (1, [], "2026-12-20", 18)
        )

    def test_outside_the_weeks_or_without_a_plan_there_is_none(self):
        self.assertIsNone(tr.plan_context(self.store, self.fp, MON - dt.timedelta(days=1)))
        self.assertIsNone(tr.plan_context(self.store, self.fp, day(21)))
        self.assertIsNone(tr.plan_context(self.store, "f" * 64, day(2)))

    def test_last_pain_and_the_hold_level(self):
        self.store.save_feedback(self.pid, "20261130-run", 6, 2, "calf", False)
        self.store.save_feedback(self.pid, "20261201-run", 7, 0, "none", False)
        out = tr.plan_context(self.store, self.fp, day(2))
        self.assertEqual(
            out["last_pain"],
            {"date": "2026-11-30", "workout_key": "20261130-run", "pain": 2, "sharp": False, "progression_hold": False},
        )
        self.store.save_feedback(self.pid, "20261202-run", 8, 1, "knee", True)
        self.assertEqual(tr.plan_context(self.store, self.fp, day(2))["last_pain"]["progression_hold"], True)
        # Feedback of a later day is not "last" for an earlier report day.
        self.assertEqual(tr.plan_context(self.store, self.fp, day(1))["last_pain"]["date"], "2026-11-30")

    def test_the_days_sharp_pain_was_logged_for(self):
        """sharp_pain_days (1.4.6): the active plan's sessions on the day they were done, and the records by date."""
        self.store.save_feedback(self.pid, "20261130-run", 6, 2, "calf", True)
        self.store.save_feedback(self.pid, "20261201-run", 7, 8, "calf", False)
        self.store.save_day_feedback(self.fp, day(2), 5, 3, "knee", True)
        self.assertEqual(tr.sharp_pain_days(self.store, self.fp, day(0), day(3)), [day(0), day(2)])
        self.assertEqual(tr.sharp_pain_days(self.store, self.fp, day(1), day(3)), [day(2)])
        self.assertEqual(tr.sharp_pain_days(self.store, self.fp, day(0), day(3), state=None), [day(2)])  # no plan
        self.store.save_day_feedback(self.fp, day(2), 5, 0, "none", False)  # corrected
        self.assertEqual(tr.sharp_pain_days(self.store, self.fp, day(1), day(3)), [])
        for store, fp in ((None, self.fp), (self.store, None), (self.store, "f" * 64)):
            self.assertEqual(tr.sharp_pain_days(store, fp, day(0), day(3)), [])

        class Broken:
            def day_feedback(self, fp, first, last):
                raise ps.StoreError("plans: database error SECRET-ROW")

        with self.assertLogs("garmin_ext.plans", "WARNING") as logs:
            self.assertEqual(tr.sharp_pain_days(Broken(), self.fp, day(0), day(3)), [])
        self.assertNotIn("SECRET", "".join(logs.output))

    def test_in_the_daily_answer_with_the_pain_cap(self):
        hard = [entry(7002, day(2), "Threshold intervals")]
        out = self.daily(day(2), hard)
        self.assertEqual(
            out["plan_context"],
            {
                "week": 1,
                "weeks": 3,
                "phase": "base",
                "week_kind": "normal",
                "races": [
                    {"race": "B", "date": "2026-12-12", "days_to": 10, "kind": "run"},
                    {"race": "A", "date": "2026-12-20", "days_to": 18},
                ],
                "last_pain": None,
                "pain_cap": False,
            },
        )
        self.assertEqual(list(out).index("plan_context"), list(out).index("plan") + 1)
        self.store.save_feedback(self.pid, "20261201-run", 7, 5, "calf", False)
        out = self.daily(day(2), hard)
        self.assertTrue(out["plan_context"]["pain_cap"])
        self.assertEqual(out["plan_context"]["last_pain"]["date"], "2026-12-01")
        self.assertEqual(out["pain_cap"]["capped"], True)

    def test_level_and_recommendation_with_and_without_the_context(self):
        hard = [entry(7002, day(2), "Threshold intervals")]
        self.store.save_feedback(self.pid, "20261201-run", 7, 5, "calf", False)
        now = self.daily(day(2), hard)
        with mock.patch.object(tr, "plan_context", None):
            before = self.daily(day(2), hard)
        self.assertNotIn("plan_context", before)
        self.assertIn("plan_context", now)
        self.assertEqual(
            {k: v for k, v in now.items() if k not in ("plan_context", "sources")},
            {k: v for k, v in before.items() if k != "sources"},
        )

    def test_a_failing_reader_drops_only_the_context(self):
        with mock.patch("plan_tracking.state._race_days", side_effect=RuntimeError("bug")):  # plan_context reads it
            out = self.daily(day(2))
        self.assertNotIn("plan_context", out)
        self.assertIn("plan", out)


if __name__ == "__main__":
    unittest.main()
