"""Tests for daily_status: the training plan section and the pain caps it feeds (PLAN_TRACKING=on)."""

from __future__ import annotations

import datetime as dt
import logging
import threading
import time
import unittest
from unittest import mock

from test_daily_status_support import (
    DAY,
    EASY_ID,
    FakeClient,
    PAIN,
    PREV,
    PROFILE,
    SESSION,
    SWIM_ID,
    THRESHOLD_ID,
    TZ,
    build,
    fake_tracking,
    fixture,
    pain_client,
    plan_client,
    run,
    setUpModule as setUpModule,
    stable,
    tearDownModule as tearDownModule,
    without_unchecked,
)

import daily_status as ds
import status_common as sc


def join_plan_threads(gate):
    """Release a held fake lookup and wait for the plan-status threads (the CI isolation check)."""
    gate.set()
    for thread in threading.enumerate():
        if thread.name == "plan-status":
            thread.join(5)


class PlanSection(unittest.TestCase):
    def setUp(self):
        self._log = (ds.log.handlers[:], ds.log.propagate)
        ds.log.handlers, ds.log.propagate = [logging.NullHandler()], False

    def tearDown(self):
        join_plan_threads(threading.Event())  # a finished lookup's thread may still be ending
        ds.log.handlers, ds.log.propagate = self._log

    stable = staticmethod(stable)

    def build_with(self, module, client=None, **kw):
        with mock.patch.dict("sys.modules", {"plan_tracking": module}):
            return build(client or plan_client(), **kw)

    def without_plans(self, **kw):
        # The answer as before plans: the plan step itself replaced by nothing.
        async def nothing(*a, **k):
            return None

        with mock.patch("daily_status.finish.add_plan", nothing):
            return build(plan_client(), **kw)

    def test_switch_off_is_byte_identical(self):
        golden = self.stable(self.without_plans(text_format="markdown"))
        for module in (None, fake_tracking(store=None), fake_tracking(raise_in="configured_store")):
            out = self.build_with(module, text_format="markdown")
            self.assertEqual(self.stable(out), golden)
            self.assertNotIn("plan", out)
            self.assertFalse(any("plan" in w for w in out["today"]))

    def active_plan(self, sessions):
        import plan_store as ps
        import plan_tracking

        store = ps.MemoryPlanStore()
        fp = store.account_fp(str(PROFILE))
        body = {"weeks": [{"week": 1, "start": "2026-03-16", "end": "2026-03-22", "sessions": sessions}]}
        pid, _, _ = store.save_preview(fp, None, dt.date(2026, 4, 26), 1, {}, body, "e" * 64)
        store.move_plan(pid, "active")
        plan_tracking.configure(lambda: store)
        self.addCleanup(plan_tracking.configure, None)
        return plan_tracking

    def test_todays_plan_session_off_the_calendar_is_a_planned_workout(self):
        # 1.2.0 app test 9a (daily status rules v2): tracking on, plan writes off, so today's threshold run of the
        # plan is not on the Garmin calendar. Before, the recommendation said no_planned_workout; now the plan's
        # session is today's planned workout (hard: the plan marks it hard_or_long), named in recommendation_plan.
        module = self.active_plan(
            [{"key": "20260318-run", "date": DAY, "role": "threshold", "km": 10.0, "minutes": 55, "hard_or_long": True}]
        )
        client = plan_client()
        client.data["schedule"] = {"data": {"workoutScheduleSummariesScalar": []}}
        out = self.build_with(module, client=client)
        self.assertEqual(out["today"], [])
        self.assertNotEqual(out["recommendation"], "no_planned_workout")
        self.assertEqual(
            out["recommendation"],
            ds.recommend(out["level"], out["flags"], [{"class": "hard_or_long", "completed": False}]),
        )
        self.assertEqual(out["recommendation_plan"], ["20260318-run"])
        self.assertEqual(out["rules_version"], 5)
        # a yellow day with two yellow flags: the plan's hard session gets the hard-day advice
        flags = [{"id": "low_hrv", "level": "yellow"}, {"id": "high_rhr", "level": "yellow"}]
        self.assertEqual(
            ds.recommend(
                "yellow",
                flags,
                ds.plan_planned(
                    [{"workout_key": "k", "hard_or_long": True, "link_status": None, "garmin_workout_id": None}],
                    {},
                    [],
                    ("done",),
                ),
            ),
            "zone2_or_shorten",
        )
        # a session on the calendar (the plan's own Garmin workout) is not counted twice; a linked one is done
        on_cal = {"workout_key": "k", "hard_or_long": True, "link_status": None, "garmin_workout_id": 5}
        self.assertEqual(ds.plan_planned([on_cal], {}, [5], ("done",)), [])
        self.assertEqual(ds.plan_planned([on_cal], {5: {"workout_key": "k"}}, [], ("done",)), [])
        self.assertEqual(
            ds.plan_planned([dict(on_cal, garmin_workout_id=None, link_status="done")], {}, [], ("done",)),
            [{"class": "hard_or_long", "completed": True, "plan": "k"}],
        )

    def test_a_draft_is_not_shown_only_the_active_plan(self):
        # The owner's live finding: with only a draft stored the report said "Plan: rest day". The status
        # reports follow the active plan only (plan_store.tracked_plan); a draft stays out until activated.
        import plan_store as ps
        import plan_tracking

        store = ps.MemoryPlanStore()
        fp = store.account_fp(str(PROFILE))
        body = {
            "weeks": [
                {
                    "week": 1,
                    "start": "2026-03-16",
                    "end": "2026-03-22",
                    "sessions": [
                        {"key": "20260317-run", "date": "2026-03-17", "role": "easy", "km": 8.0, "minutes": 50}
                    ],
                }
            ]
        }
        pid, _, _ = store.save_preview(fp, None, dt.date(2026, 4, 26), 1, {}, body, "d" * 64)
        plan_tracking.configure(lambda: store)
        self.addCleanup(plan_tracking.configure, None)
        out = self.build_with(plan_tracking, text_format="markdown")
        self.assertIsNone(out.get("plan"))
        self.assertNotIn("Plan:", out["text"])
        self.assertEqual(store.links(pid), [])  # nothing tracked for a draft
        store.move_plan(pid, "active")
        out = self.build_with(plan_tracking, text_format="markdown")
        self.assertEqual((out["plan"]["role"], out["plan"]["date"]), ("rest", DAY))
        self.assertIn("Plan: rest day", out["text"])

    def test_switch_off_makes_no_database_call(self):
        mod = fake_tracking(store=None)
        self.build_with(mod)
        self.assertEqual([c[0] for c in mod.calls], ["configured_store"])

    def test_plan_and_today_plan_with_the_switch_on(self):
        mod = fake_tracking(ours={EASY_ID: {"workout_key": "wk-1", "role": "easy", "other": 1}})
        out = self.build_with(mod, text_format="markdown")
        expected = {k: v for k, v in SESSION.items() if k != "extra"}
        self.assertEqual(out["plan"], expected)
        self.assertEqual(out["today"][0]["plan"], {"workout_key": "wk-1", "role": "easy"})
        self.assertNotIn("plan", out["tomorrow"][0])
        names = [c[0] for c in mod.calls]
        self.assertEqual(
            names, ["configured_store", "account_fp", "refresh_links", "today_plan", "ours_by_garmin_id", "recent_pain"]
        )
        self.assertEqual(mod.calls[1][2], str(PROFILE))
        _, _, fp, day, activities, scheduled, tz = mod.calls[2]
        self.assertEqual(tz, TZ)
        self.assertEqual((fp, day), ("fp-1", dt.date(2026, 3, 18)))
        self.assertEqual(mod.refresh_today, dt.date(2026, 3, 18))  # the report clock's date, for settling
        self.assertTrue(activities and all(isinstance(a, dict) for a in activities))
        self.assertEqual(len(activities), len(fixture("activities_prev")) + len(fixture("activities_today")))
        self.assertEqual([e["workoutId"] for e in scheduled], [EASY_ID, THRESHOLD_ID, SWIM_ID])
        self.assertEqual(mod.calls[4][3], [EASY_ID])
        self.assertIn("Plan: easy run 8 km 50 min", out["text"])
        self.assertNotIn("feedback due", out["text"])
        # The plan changes no rule: level, flags and recommendation as without plans.
        base = self.without_plans()
        for key in ("level", "flags", "recommendation", "missing", "rules_version"):
            self.assertEqual(out[key], base[key])

    def test_feedback_due_and_link_status_in_the_text(self):
        session = dict(SESSION, link_status="done_late", feedback_due=1)
        out = self.build_with(fake_tracking(session=session), text_format="markdown")
        self.assertIs(out["plan"]["feedback_due"], True)
        self.assertIn("(done a day late); feedback due (effort and pain)", out["text"])
        self.assertLessEqual(sc.word_count(out["text"]), ds.MAX_WORDS)

    def test_rest_day_and_feedback_for_yesterday(self):
        session = {
            "workout_key": None,
            "date": DAY,
            "role": "rest",
            "sport": None,
            "planned_km": None,
            "planned_min": None,
            "link_status": None,
            "feedback_due": True,
            "feedback_for": "wk-0",
        }
        out = self.build_with(fake_tracking(session=session), text_format="markdown")
        self.assertEqual(out["plan"], session)
        self.assertIn("Plan: rest day; feedback due (effort and pain)", out["text"])

    def test_no_session_today_is_null(self):
        out = self.build_with(fake_tracking(session=None), text_format="markdown")
        self.assertIn("plan", out)
        self.assertIsNone(out["plan"])
        self.assertNotIn("Plan:", out["text"])

    def test_failures_leave_the_report_without_plan(self):
        golden = self.stable(self.without_plans())
        for name in ("account_fp", "refresh_links", "today_plan", "ours_by_garmin_id"):
            with self.subTest(name=name), self.assertLogs(ds.log, "WARNING") as logs:
                out = self.build_with(fake_tracking(raise_in=name, ours={EASY_ID: {"workout_key": "k"}}))
            self.assertEqual(self.stable(without_unchecked(out)), golden)
            self.assertNotIn("secret", "\n".join(logs.output))
        self.assertEqual(self.stable(without_unchecked(self.build_with(fake_tracking(account=None)))), golden)

    def test_no_profile_id_no_plan(self):
        mod = fake_tracking()
        out = self.build_with(mod, client=FakeClient())
        self.assertNotIn("plan", out)
        self.assertNotIn("account_fp", [c[0] for c in mod.calls])

    def test_slow_lookup_is_cut_and_the_report_succeeds(self):
        gate = threading.Event()
        self.addCleanup(join_plan_threads, gate)
        with mock.patch("daily_status.plan.PLAN_TIMEOUT_S", 0.05), self.assertLogs(ds.log, "WARNING") as logs:
            started = time.monotonic()
            out = self.build_with(fake_tracking(gate=gate))
        self.assertLess(time.monotonic() - started, 2.5)  # the held lookup is not waited for
        self.assertNotIn("plan", out)
        self.assertIn("longer than", logs.output[0])
        join_plan_threads(gate)

    def test_key_mode_and_probe_never_look(self):
        mod = fake_tracking()
        self.build_with(mod, key_mode=True)
        self.build_with(mod, probe=True)
        self.assertEqual(mod.calls, [])

    pain_client = staticmethod(pain_client)

    def test_pain_caps_a_hard_session_on_the_calendar(self):
        golden = self.build_with(fake_tracking(), client=self.pain_client(hard_today=True), text_format="markdown")
        # recovery_incomplete (8.5 h left on a hard day): yellow, as planned but stop if it feels wrong.
        self.assertEqual((golden["level"], golden["recommendation"]), ("yellow", "as_planned_may_stop"))
        self.assertNotIn("pain_cap", golden)
        out = self.build_with(
            fake_tracking(pain=dict(PAIN, extra="dropped")),
            client=self.pain_client(hard_today=True),
            text_format="markdown",
        )
        self.assertEqual(out["recommendation"], "zone2_or_shorten")
        self.assertEqual(out["recommendation_en"], ds.RECOMMENDATION_EN["zone2_or_shorten"])
        self.assertEqual(
            out["pain_cap"],
            {
                "source": "plan_session",
                "workout_key": "20260317-run",
                "date": PREV,
                "role": "long",
                "sport": "run",
                "pain": 5,
                "pain_location": "calf",
                "sharp": False,
                "threshold": 4,
                "capped": True,
                "recommendation_uncapped": "as_planned_may_stop",
                "advice_en": ds.PAIN_CAP_ADVICE_EN,
            },
        )
        self.assertEqual(list(out)[-4:], ["plan", "pain_cap", "sources", "text"])
        # Flags and level are the rules' own; only the recommendation moved.
        for key in ("level", "flags", "missing", "rules_version"):
            self.assertEqual(out[key], golden[key])
        self.assertIn("Recommendation: **Turn the session into Zone 2 or shorten it.**", out["text"])
        self.assertIn(
            "Pain 5, calf after the long run planned for 2026-03-17: no hard session today; if it persists or is "
            "sharp, see a physiotherapist or doctor",
            out["text"],
        )
        self.assertLessEqual(sc.word_count(out["text"]), ds.MAX_WORDS)

    def test_the_pain_line_keeps_the_text_within_max_words(self):
        """A red day with most flags, a two-session plan day with feedback due and a sharp pain cap: the pain line
        shortens (compact text) and the plan line may go, so the text stays within MAX_WORDS; the pain line and
        the recommendation stay."""
        ids = (
            "low_hrv",
            "hrv_low_trend",
            "high_rhr",
            "sleep_debt",
            "low_readiness",
            "load_spike",
            "recovery_incomplete",
        )
        work = {
            "name": "Very long workout name number one",
            "sport": "run",
            "class": "hard_or_long",
            "completed": False,
            "planned_km": 21.1,
            "planned_min": 120,
        }
        status = {
            "kind": "daily_status",
            "date": DAY,
            "level": "red",
            "recommendation": "short_zone2_or_rest",
            "recovery": {
                "sleep_hhmm": "5:10",
                "sleep_score": 55,
                "hrv": 40,
                "hrv_7d": 55,
                "rhr": 60,
                "rhr_7d": 52,
                "readiness": 20,
                "readiness_level": "POOR",
                "recovery_hours": 40,
            },
            "load": {
                "acwr": 1.7,
                "acwr_status": "VERY_HIGH",
                "yesterday": [
                    {"sport": "run", "name": "Long run with friends", "distance_km": 30, "duration_min": 170}
                ],
            },
            "today": [work, dict(work, sport="bike", **{"class": "easy"})],
            "plan": {
                "workout_key": "k",
                "role": "threshold",
                "sport": "run",
                "planned_km": 12,
                "planned_min": 60,
                "feedback_due": True,
                "plans": [
                    {"role": "threshold", "sport": "run", "planned_km": 12, "planned_min": 60},
                    {"role": "easy", "sport": "swim", "planned_km": 2, "planned_min": 45, "link_status": "done"},
                ],
            },
            "today_done": [{"sport": "swim", "name": "Morning swim in the pool", "distance_km": 2, "duration_min": 45}],
            "tomorrow": [work],
            "flags": [ds._flag(i, ds.THRESHOLDS) for i in ids],
            "pain_cap": {
                "workout_key": "x",
                "date": PREV,
                "role": "long",
                "sport": "run",
                "pain": 7,
                "pain_location": "lower_back",
                "sharp": True,
            },
        }
        text = ds.render_text(status)
        self.assertLessEqual(sc.word_count(text), ds.MAX_WORDS)
        self.assertIn("Pain 7, lower back, sharp: no hard session today", text)
        self.assertIn("Recommendation:", text)

    def test_pain_with_only_easy_sessions_left_keeps_the_code(self):
        out = self.build_with(
            fake_tracking(pain=dict(PAIN, sharp=True, pain=2, pain_location="none")),
            client=self.pain_client(),
            text_format="markdown",
        )
        self.assertEqual(out["recommendation"], "as_planned")
        self.assertEqual((out["pain_cap"]["capped"], out["pain_cap"]["recommendation_uncapped"]), (False, "as_planned"))
        self.assertIn("Pain 2, sharp after the long run", out["text"])

    def test_pain_with_the_plans_hard_session_left(self):
        out = self.build_with(fake_tracking(pain=dict(PAIN, hard_left=True)), client=self.pain_client())
        self.assertEqual((out["recommendation"], out["pain_cap"]["capped"]), ("zone2_or_shorten", True))
        self.assertNotIn("hard_left", out["pain_cap"])

    def test_no_pain_no_cap(self):
        golden = self.without_plans(text_format="markdown")
        out = self.build_with(fake_tracking(pain=None), text_format="markdown")
        self.assertNotIn("pain_cap", out)
        self.assertNotIn("Pain ", out["text"])
        for key in ("level", "flags", "recommendation", "recommendation_en", "missing", "rules_version"):
            self.assertEqual(out[key], golden[key])
        # Without the plan section (lookup failed or slow) there is no cap either: the answer without plans.
        self.assertEqual(
            self.stable(without_unchecked(self.build_with(fake_tracking(raise_in="recent_pain", pain=PAIN)))),
            self.stable(self.without_plans()),
        )

    def test_rules_v4_reads_the_pain_by_date(self):
        # Without a record by date the v4 lookup gives the v3 answer, byte for byte.
        for pain in (None, PAIN, dict(PAIN, hard_left=True)):
            with self.subTest(pain=pain):
                v3 = self.build_with(fake_tracking(pain=pain), client=self.pain_client(), text_format="markdown")
                mod = fake_tracking(pain=pain, day_pain=None)
                v4 = self.build_with(mod, client=self.pain_client(), text_format="markdown")
                self.assertEqual(self.stable(v4), self.stable(v3))
                self.assertEqual(mod.calls[-1][:4], ("recent_day_pain", "store", "fp-1", dt.date(2026, 3, 18)))
        # A record by date alone, today's threshold run on the calendar: capped, and named by date in the text.
        by_date = {"date": DAY, "pain": 6, "pain_location": "hamstring", "sharp": False, "hard_left": False}
        out = self.build_with(
            fake_tracking(day_pain=by_date), client=self.pain_client(hard_today=True), text_format="markdown"
        )
        self.assertEqual((out["recommendation"], out["pain_cap"]["source"]), ("zone2_or_shorten", "logged_by_date"))
        self.assertEqual(out["pain_cap"]["advice_en"], ds.PAIN_CAP_ADVICE_BY_DATE_EN)
        self.assertIn(f"Pain 6, hamstring, logged for {DAY}: no hard session today", out["text"])
        # A reader that raises (a bug: the real one answers None on a failure) drops the plan section, as any does.
        out = self.build_with(
            fake_tracking(day_pain=by_date, raise_in="recent_day_pain"), client=self.pain_client(hard_today=True)
        )
        self.assertNotIn("pain_cap", out)
        self.assertNotIn("plan", out)

    def test_profile_id_sources(self):
        self.assertEqual(ds.profile_id({"stats": {"userProfileId": 5}}), "5")
        self.assertEqual(
            ds.profile_id({"stats": {"userProfileId": True}, "sleep": {"dailySleepDTO": {"userProfilePK": " 6 "}}}), "6"
        )
        self.assertEqual(ds.profile_id({"hrv": {"userProfilePk": 7}}), "7")
        self.assertIsNone(ds.profile_id({"stats": {"userProfileId": " "}, "hrv": {"userProfilePk": 1.5}}))

    def test_plan_call_after_the_loop_closed(self):
        gate = threading.Event()
        self.addCleanup(join_plan_threads, gate)

        def work():
            gate.wait(2)
            return 1

        async def main():
            return await ds.plan_call(work, 0.01)

        with self.assertLogs(ds.log, "WARNING"):
            self.assertIsNone(run(main()))
        join_plan_threads(gate)  # the thread now finds the loop closed and ends quietly
