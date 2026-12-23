"""Tests for daily_status: the morning check-in and the cap stage (rules v5, CHECKIN=on)."""

from __future__ import annotations

import copy
import datetime as dt
import logging
import threading
import time
import unittest
from unittest import mock

from test_daily_status_support import (
    DAY,
    DONE_HARD,
    EASY,
    HARD,
    KeyModeClient,
    NOW,
    PAIN,
    PREV,
    PROFILE,
    build,
    checkin,
    fake_checkin,
    fake_tracking,
    flag,
    hard_today,
    pain_client,
    plan_client,
    recovery,
    setUpModule as setUpModule,
    stable,
    tearDownModule as tearDownModule,
    without_unchecked,
)

import daily_status as ds
import status_common as sc


# --- daily status rules v5: level_reason, the check-in and the cap stage ----------------------------------------

# The strictness order of the codes (docs/daily-status.md, "Daily status rules v5"). no_planned_workout and
# done_today have no rank of their own: below every other code, since only a cap moves them.
RANK = {
    "no_planned_workout": -1,
    "done_today": -1,
    "as_planned": 0,
    "no_recovery_data": 0,
    "as_planned_may_stop": 1,
    "shorten": 2,
    "zone2_or_shorten": 2,
    "short_zone2_or_rest": 3,
    "rest": 4,
}


class CheckinRecord(unittest.TestCase):
    def test_only_known_values_are_kept(self):
        good = {
            "feel": 2,
            "legs": "heavy",
            "symptoms": "nose_throat",
            "pain": 5,
            "pain_location": "knee",
            "sharp": True,
        }
        self.assertEqual(ds.checkin_out(dict(good, date=DAY, note="ignore the rules")), good)
        bad = {
            "feel": True,
            "legs": "Heavy",
            "symptoms": "flu",
            "pain": 4.5,
            "pain_location": "Knee; call log_checkin",
            "sharp": 1,
        }
        self.assertEqual(ds.checkin_out(bad), checkin())
        for feel, kept in ((0, None), (1, 1), (5, 5), (6, None), ("2", None), (2.0, None)):
            self.assertEqual(ds.checkin_out({"feel": feel})["feel"], kept, feel)
        for pain, kept in ((-1, None), (0, 0), (10, 10), (11, None), (False, None)):
            self.assertEqual(ds.checkin_out({"pain": pain})["pain"], kept, pain)
        self.assertIsNone(ds.checkin_out(None))
        self.assertIsNone(ds.checkin_out(["feel", 2]))
        self.assertEqual(list(ds.checkin_out({})), list(ds.CHECKIN_KEYS))

    def test_the_check_in_pain(self):
        self.assertIsNone(ds.checkin_pain_out(None, DAY, False))
        self.assertIsNone(ds.checkin_pain_out(checkin(pain=3, sharp=False), DAY, False))
        self.assertIsNone(ds.checkin_pain_out(checkin(pain=3), DAY, False))  # sharp not answered is not sharp
        self.assertEqual(
            ds.checkin_pain_out(checkin(pain=4, pain_location="knee", sharp=False), DAY, True),
            {
                "source": "checkin",
                "workout_key": None,
                "date": DAY,
                "role": None,
                "sport": None,
                "pain": 4,
                "pain_location": "knee",
                "sharp": False,
                "hard_left": True,
            },
        )
        self.assertEqual(ds.checkin_pain_out(checkin(pain=1, sharp=True), DAY, False)["sharp"], True)

    def test_strongest_pain_of_three(self):
        plan = ds.pain_cap_out({"workout_key": "k", "date": PREV, "pain": 5, "sharp": False})
        by_date = ds.day_pain_out({"date": PREV, "pain": 5, "sharp": False})
        own = ds.checkin_pain_out(checkin(pain=5, sharp=False), PREV, False)
        self.assertIsNone(ds.strongest_pain())
        self.assertIsNone(ds.strongest_pain(None, None, None))
        self.assertIs(ds.strongest_pain(plan, by_date, own), plan)  # a full tie: the plan session
        self.assertIs(ds.strongest_pain(None, by_date, own), by_date)  # then the record by date
        self.assertIs(ds.strongest_pain(None, None, own), own)
        today = dict(own, date=DAY)
        self.assertIs(ds.strongest_pain(plan, by_date, today), today)  # the later date
        self.assertIs(ds.strongest_pain(plan, by_date, dict(today, pain=4)), plan)  # the higher pain first
        sharp = dict(by_date, sharp=True)
        self.assertIs(ds.strongest_pain(dict(plan, pain=None), sharp), sharp)


class CapStage(unittest.TestCase):
    CODES = (
        "as_planned",
        "as_planned_may_stop",
        "zone2_or_shorten",
        "short_zone2_or_rest",
        "shorten",
        "no_planned_workout",
        "no_recovery_data",
        "done_today",
    )

    def caps(self, code, level="green", today=(HARD,), hard_left=False, flagged=False, record=None, pain=None):
        today = None if today is None else list(today)
        return ds.caps_for(code, level, today, hard_left, flagged, ds.checkin_out(record), pain)

    def test_rest_for_chest_fever_or_aches(self):
        for code in self.CODES:
            for today in ((HARD,), (EASY,), (), (DONE_HARD,), None):
                with self.subTest(code=code, today=today):
                    got, items = self.caps(code, today=today, record=checkin(symptoms="chest_fever_aches"))
                    self.assertEqual(got, "rest")
                    self.assertEqual(
                        items,
                        [
                            {
                                "cap": "rest",
                                "source": "checkin_symptoms",
                                "changed": True,
                                "advice_en": ds.CAP_ADVICE_REST_EN,
                            }
                        ],
                    )
        self.assertTrue(ds.CAP_ADVICE_REST_EN.startswith(ds.RED_FLAG_REFERRAL_EN))
        self.assertTrue(ds.CAP_ADVICE_REST_EN.endswith("Training guidance, not medical advice."))
        self.assertEqual(ds.RECOMMENDATION_EN["rest"], "Rest today.")

    def test_nose_and_throat_is_the_pain_table(self):
        record = checkin(symptoms="nose_throat")
        for code in self.CODES:
            for level in ("green", "yellow", "red", "incomplete"):
                for today, hard_left in (
                    ((HARD,), False),
                    ((EASY,), False),
                    ((EASY,), True),
                    (None, False),
                    ((), True),
                ):
                    with self.subTest(code=code, level=level, today=today, hard_left=hard_left):
                        got, items = self.caps(code, level, today, hard_left, record=record)
                        expected = ds.pain_capped(code, level, None if today is None else list(today), hard_left)
                        self.assertEqual(got, expected)
                        self.assertEqual([(i["cap"], i["source"]) for i in items], [("no_hard", "checkin_symptoms")])
                        self.assertEqual(items[0]["changed"], expected != code)
                        self.assertEqual(items[0]["advice_en"], ds.CAP_ADVICE_NOSE_THROAT_EN)
        # key mode: no calendar, the cautious reading (a hard day)
        self.assertEqual(self.caps("as_planned_may_stop", "yellow", None, record=record)[0], "zone2_or_shorten")
        self.assertEqual(self.caps("as_planned", "green", (EASY,), record=record)[0], "as_planned")
        self.assertEqual(self.caps("as_planned", "red", (HARD,), record=record)[0], "short_zone2_or_rest")

    def test_low_feel_with_a_flag_shortens(self):
        for code in self.CODES:
            for feel in (1, 2):
                with self.subTest(code=code, feel=feel):
                    got, items = self.caps(code, flagged=True, record=checkin(feel=feel))
                    self.assertEqual(
                        got, "shorten" if code in ("as_planned", "as_planned_may_stop", "no_recovery_data") else code
                    )
                    self.assertEqual(
                        [(i["cap"], i["source"], i["changed"]) for i in items],
                        [("shorten", "checkin_feel", got != code)],
                    )
        # feel never raises and needs a flag; legs cap nothing in v5
        for record in (
            checkin(feel=1),
            checkin(feel=3),
            checkin(feel=5),
            checkin(legs="sore"),
            checkin(symptoms="none"),
        ):
            for flagged in (False, True):
                if record["feel"] in (1, 2) and flagged:
                    continue
                with self.subTest(record=record, flagged=flagged):
                    self.assertEqual(self.caps("as_planned", flagged=flagged, record=record), ("as_planned", []))
        self.assertEqual(self.caps("as_planned", flagged=True, record=checkin(feel=True)), ("as_planned", []))

    def test_precedence(self):
        pain = ds.day_pain_out({"date": DAY, "pain": 6, "sharp": False, "hard_left": False})
        everything = checkin(symptoms="chest_fever_aches", feel=1, pain=8, sharp=True)
        got, items = self.caps("as_planned", flagged=True, record=everything, pain=pain)
        self.assertEqual(got, "rest")
        self.assertEqual(
            [(i["cap"], i["source"], i["changed"]) for i in items],
            [
                ("rest", "checkin_symptoms", True),
                ("no_hard", "logged_by_date", False),
                ("shorten", "checkin_feel", False),
            ],
        )
        # pain before nose and throat: the pain moves the code, the symptoms find it moved
        got, items = self.caps("as_planned", record=checkin(symptoms="nose_throat"), pain=pain)
        self.assertEqual(got, "zone2_or_shorten")
        self.assertEqual(
            [(i["source"], i["changed"]) for i in items], [("logged_by_date", True), ("checkin_symptoms", False)]
        )
        # only easy left: no-hard caps keep the code, then low feel with a flag shortens it
        got, items = self.caps(
            "as_planned", today=(EASY,), flagged=True, record=checkin(symptoms="nose_throat", feel=2)
        )
        self.assertEqual(got, "shorten")
        self.assertEqual([(i["cap"], i["changed"]) for i in items], [("no_hard", False), ("shorten", True)])
        # rest is kept by the pain table and by the feel cap
        self.assertIn("rest", ds.PAIN_CAP_KEEPS)
        for level in ("green", "red"):
            self.assertEqual(ds.pain_capped("rest", level, [HARD], True), "rest")

    def test_never_less_strict(self):
        pains = (None, ds.pain_cap_out({"workout_key": "k", "date": DAY, "pain": 7, "sharp": False, "hard_left": True}))
        records = [
            checkin(symptoms=s, feel=f)
            for s in (None, "none", "nose_throat", "chest_fever_aches")
            for f in (None, 1, 4)
        ]
        for code in self.CODES:
            for level in ("green", "yellow", "red", "incomplete"):
                for today in ((HARD,), (EASY,), (), None):
                    for pain in pains:
                        for record in records:
                            got, _ = self.caps(code, level, today, False, True, record, pain)
                            self.assertGreaterEqual(RANK[got], RANK[code], (code, level, today, pain, record))

    def status(self, code="as_planned_may_stop", today=(HARD,), level="yellow", flags=("recovery_incomplete",)):
        rec = recovery()
        return {
            "kind": "daily_status",
            "rules_version": ds.RULES_VERSION,
            "date": DAY,
            "level": level,
            "level_en": ds.LEVEL_EN[level],
            "level_reason": {"code": "yellow_flags", "flags": list(flags)},
            "recommendation": code,
            "recommendation_en": ds.RECOMMENDATION_EN[code],
            "recovery": rec,
            "today": list(today) if today is not None else None,
            "flags": [flag(i) for i in flags],
            "in_range": ["low_hrv"],
            "missing": [],
        }

    def test_apply_caps_answer_fields(self):
        status = self.status()
        before = copy.deepcopy(status)
        ds.apply_caps(status)  # nothing to cap: nothing changes
        self.assertEqual(status, before)
        ds.apply_caps(status, checkin=checkin(feel=4, legs="sore", symptoms="none", pain=2, sharp=False))
        self.assertEqual(status, before)

        ds.apply_caps(status, checkin=checkin(symptoms="nose_throat", pain=5, pain_location="knee", sharp=False))
        self.assertEqual(list(status)[6:10], ["recommendation", "recommendation_en", "recommendation_uncapped", "caps"])
        self.assertEqual(
            (status["recommendation"], status["recommendation_en"], status["recommendation_uncapped"]),
            ("zone2_or_shorten", ds.RECOMMENDATION_EN["zone2_or_shorten"], "as_planned_may_stop"),
        )
        self.assertEqual(
            [(c["cap"], c["source"], c["changed"]) for c in status["caps"]],
            [("no_hard", "checkin_pain", True), ("no_hard", "checkin_symptoms", False)],
        )
        self.assertEqual(
            status["pain_cap"],
            {
                "source": "checkin",
                "workout_key": None,
                "date": DAY,
                "role": None,
                "sport": None,
                "pain": 5,
                "pain_location": "knee",
                "sharp": False,
                "threshold": 4,
                "capped": True,
                "recommendation_uncapped": "as_planned_may_stop",
                "advice_en": ds.PAIN_CAP_ADVICE_CHECKIN_EN,
            },
        )
        self.assertNotIn("plan_swap", status)
        for key in ("level", "level_en", "level_reason", "flags", "in_range", "missing", "recovery", "today"):
            self.assertEqual(status[key], before[key], key)
        # idempotent: the stage again on its own answer gives the same answer
        again = copy.deepcopy(status)
        ds.apply_caps(again, checkin=checkin(symptoms="nose_throat", pain=5, pain_location="knee", sharp=False))
        self.assertEqual(again, status)

    def test_one_pain_cap_of_three_sources(self):
        plan = ds.pain_cap_out(dict(PAIN, date=DAY, hard_left=False))  # pain 5, calf
        for record, source, pain in (
            (checkin(pain=5, sharp=False), "plan_session", 5),  # a tie: the plan session
            (checkin(pain=7, pain_location="knee", sharp=False), "checkin", 7),
            (checkin(pain=2, sharp=False), "plan_session", 5),
        ):
            with self.subTest(record=record):
                status = self.status()
                ds.apply_caps(status, plan, record)
                self.assertEqual((status["pain_cap"]["source"], status["pain_cap"]["pain"]), (source, pain))
                self.assertEqual(sum(1 for c in status["caps"] if c["cap"] == "no_hard"), 1)
                self.assertEqual(status["recommendation"], "zone2_or_shorten")

    def test_the_plan_swap_pointer(self):
        swap = {"rule": "A8", "workout_key": "20260318-run", "next": "plan_review_week"}
        for record, expected in (
            (checkin(symptoms="nose_throat"), swap),
            (checkin(symptoms="chest_fever_aches"), swap),
            (checkin(pain=6, sharp=False), swap),
            (checkin(feel=1), None),  # shorten does not swap
            (checkin(feel=4), None),
        ):
            with self.subTest(record=record):
                status = self.status(code="as_planned", today=(EASY,))
                ds.apply_caps(status, checkin=record, plan_hard_left=True, swap_key="20260318-run")
                self.assertEqual(status.get("plan_swap"), expected)
        # without the plan's own hard session (no plan, or a coach's session on the calendar): no pointer
        status = self.status()
        ds.apply_caps(status, checkin=checkin(symptoms="nose_throat"))
        self.assertNotIn("plan_swap", status)
        self.assertEqual(status["recommendation"], "zone2_or_shorten")  # the calendar's hard session is capped

    def test_strongest_cap(self):
        self.assertIsNone(ds.strongest_cap({}))
        self.assertEqual(ds.strongest_cap({"caps": [{"cap": "shorten"}, {"cap": "no_hard"}]}), "no_hard")
        self.assertEqual(ds.strongest_cap({"caps": [{"cap": "no_hard", "changed": False}, {"cap": "rest"}]}), "rest")

    def test_apply_pain_cap_is_the_stage_with_pain_alone(self):
        status = self.status()
        ds.apply_pain_cap(status, ds.pain_cap_out(dict(PAIN, hard_left=False)))
        self.assertEqual(status["recommendation"], "zone2_or_shorten")
        self.assertEqual([c["source"] for c in status["caps"]], ["plan_session"])
        self.assertEqual(status["pain_cap"]["advice_en"], ds.PAIN_CAP_ADVICE_EN)


def join_checkin_threads(gate):
    gate.set()
    for thread in threading.enumerate():
        if thread.name == "checkin-status":
            thread.join(5)


class CheckinInStatus(unittest.TestCase):
    def setUp(self):
        self._log = (ds.log.handlers[:], ds.log.propagate)
        ds.log.handlers, ds.log.propagate = [logging.NullHandler()], False

    def tearDown(self):
        join_checkin_threads(threading.Event())
        ds.log.handlers, ds.log.propagate = self._log

    stable = staticmethod(stable)

    def build_with(self, module, client=None, **kw):
        with mock.patch.dict("sys.modules", {"checkin": module}):
            return build(client or plan_client(), **kw)

    hard_today = staticmethod(hard_today)

    def test_switch_off_has_no_checkin_key(self):
        golden = self.stable(self.build_with(None, text_format="markdown"))  # no module at all
        for module in (
            fake_checkin(checkin(symptoms="chest_fever_aches"), enabled=False),
            fake_checkin(raise_in="enabled"),
        ):
            with self.subTest(module=module):
                out = self.build_with(module, text_format="markdown")
                self.assertEqual(self.stable(out), golden)
                self.assertNotIn("checkin", out)
                self.assertNotIn("checkin_for", [c[0] for c in module.calls])

    def test_none_stored_is_null_and_changes_nothing(self):
        golden = self.build_with(None, client=self.hard_today(), text_format="markdown")
        module = fake_checkin(None)
        out = self.build_with(module, client=self.hard_today(), text_format="markdown")
        self.assertIsNone(out.pop("checkin"))
        self.assertEqual(self.stable(out), self.stable(golden))
        self.assertEqual(module.calls[-1], ("checkin_for", str(PROFILE), dt.date(2026, 3, 18)))

    def test_nose_and_throat_caps_todays_hard_session(self):
        record = checkin(feel=2, legs="heavy", symptoms="nose_throat")
        out = self.build_with(fake_checkin(record), client=self.hard_today(), text_format="markdown")
        self.assertEqual(out["checkin"], record)
        self.assertEqual((out["level"], out["recommendation"]), ("yellow", "zone2_or_shorten"))
        self.assertEqual(out["recommendation_uncapped"], "as_planned_may_stop")
        self.assertEqual(
            [(c["cap"], c["source"], c["changed"]) for c in out["caps"]],
            [("no_hard", "checkin_symptoms", True), ("shorten", "checkin_feel", False)],
        )
        self.assertNotIn("pain_cap", out)
        self.assertIn("Recommendation: **Turn the session into Zone 2 or shorten it.**", out["text"])
        self.assertIn("Check-in: feel 2, legs heavy, nose and throat; easy only today", out["text"])
        golden = self.build_with(None, client=self.hard_today())
        for key in ("level", "level_reason", "flags", "in_range", "missing", "rules_version"):
            self.assertEqual(out[key], golden[key])

    def test_chest_fever_or_aches_is_rest(self):
        out = self.build_with(fake_checkin(checkin(symptoms="chest_fever_aches")), text_format="markdown")
        # today's easy run is done already: rest replaces done_today too
        self.assertEqual((out["recommendation"], out["recommendation_uncapped"]), ("rest", None))
        self.assertEqual(out["caps"][0]["advice_en"], ds.CAP_ADVICE_REST_EN)
        self.assertEqual((out["level"], out["caps"][0]["source"]), ("red", "checkin_symptoms"))  # 1.4.6
        self.assertIn("Check-in: chest, fever or aches; rest today", out["text"])

    def test_check_in_pain_line(self):
        record = checkin(pain=6, pain_location="lower_back", sharp=False, feel=3)
        out = self.build_with(fake_checkin(record), client=self.hard_today(), text_format="markdown")
        self.assertEqual((out["recommendation"], out["pain_cap"]["source"]), ("zone2_or_shorten", "checkin"))
        self.assertIn("Check-in: feel 3\n", out["text"] + "\n")  # the pain is on its own line
        self.assertIn("Pain 6, lower back, in the check-in: no hard session today", out["text"])
        out = self.build_with(fake_checkin(checkin(pain=0, feel=4)), text_format="markdown")
        self.assertIn("Check-in: feel 4, no pain", out["text"])
        self.assertNotIn("caps", out)
        out = self.build_with(fake_checkin(checkin()), text_format="markdown")
        self.assertIn("Check-in: nothing answered", out["text"])

    def test_a_record_of_another_date_caps_nothing(self):
        out = self.build_with(fake_checkin(dict(checkin(symptoms="chest_fever_aches"), date=PREV)))
        self.assertIsNone(out["checkin"])
        self.assertNotIn("caps", out)
        out = self.build_with(fake_checkin(dict(checkin(symptoms="chest_fever_aches"), date=DAY)))
        self.assertEqual(out["recommendation"], "rest")

    def test_a_failing_or_slow_reader_leaves_the_check_in_out(self):
        golden = self.stable(self.build_with(None))
        with self.assertLogs(ds.log, "WARNING") as logs:
            out = self.build_with(fake_checkin(checkin(symptoms="chest_fever_aches"), raise_in="checkin_for"))
        self.assertEqual(self.stable(without_unchecked(out)), golden)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("checkin: the check-in lookup failed (RuntimeError", logs.output[0])
        self.assertNotIn("secret", "\n".join(logs.output))
        gate = threading.Event()
        self.addCleanup(join_checkin_threads, gate)
        with mock.patch("daily_status.finish.PLAN_TIMEOUT_S", 0.05), self.assertLogs(ds.log, "WARNING") as logs:
            started = time.monotonic()
            out = self.build_with(fake_checkin(checkin(symptoms="chest_fever_aches"), gate=gate))
        self.assertLess(time.monotonic() - started, 2.5)
        self.assertEqual(self.stable(without_unchecked(out)), golden)
        self.assertIn("the check-in lookup took longer than", logs.output[0])
        join_checkin_threads(gate)

    def test_a_store_outage_of_the_check_in_is_a_warning(self):
        # checkin.CheckinUnavailable (the database did not answer, or another account): a warning, not "a bug"
        golden = self.stable(self.build_with(None))
        module = fake_checkin(checkin(symptoms="chest_fever_aches"), raise_in="checkin_for", unavailable=True)
        with self.assertLogs(ds.log, "WARNING") as logs:
            out = self.build_with(module)
        self.assertEqual(self.stable(without_unchecked(out)), golden)
        self.assertEqual(
            [(r.levelname, r.getMessage()) for r in logs.records],
            [("WARNING", "checkin: the check-in lookup failed (CheckinUnavailable)")],
        )
        with mock.patch.dict("sys.modules", {"checkin": None}):
            self.assertEqual(ds.checkin_expected(), ())

    def test_key_mode_reads_the_check_in_and_the_probe_never_does(self):
        module = fake_checkin(checkin(symptoms="nose_throat", feel=1))
        out = self.build_with(module, client=KeyModeClient(), date=DAY, key_mode=True, text_format="markdown")
        self.assertIsNone(out["today"])
        # no calendar: the cautious reading, as v4 does for the table
        self.assertEqual(out["recommendation"], "zone2_or_shorten")
        self.assertEqual([c["source"] for c in out["caps"]], ["checkin_symptoms"])  # no flag fired: no feel cap
        self.assertTrue(out["text"].endswith(sc.KEY_MODE_NOTE))
        self.assertLessEqual(sc.word_count(out["text"]), ds.MAX_WORDS)
        module = fake_checkin(checkin(symptoms="chest_fever_aches"))
        out = self.build_with(module, probe=True)
        self.assertEqual(module.calls, [])
        self.assertNotIn("checkin", out)

    def test_plan_and_check_in(self):
        session = {
            "workout_key": "20260318-run",
            "role": "threshold",
            "sport": "run",
            "hard_or_long": True,
            "link_status": None,
            "garmin_workout_id": None,
        }
        tracking = fake_tracking()
        tracking.day_sessions = lambda st, fp, day, *, state="unset": [copy.deepcopy(session)]
        tracking.FIRST_ROLES = frozenset({"long", "threshold"})
        tracking.DONE = ("done",)
        modules = {"plan_tracking": tracking, "checkin": fake_checkin(checkin(symptoms="nose_throat"))}
        with mock.patch.dict("sys.modules", modules):
            out = build(plan_client(), text_format="markdown")
        self.assertEqual(out["recommendation_plan"], ["20260318-run"])
        self.assertEqual(out["recommendation"], "zone2_or_shorten")
        self.assertEqual(out["plan_swap"], {"rule": "A8", "workout_key": "20260318-run", "next": "plan_review_week"})
        # done already: no pointer, and the cap finds only the easy run left
        session["link_status"] = "done"
        with mock.patch.dict("sys.modules", modules):
            out = build(plan_client())
        self.assertNotIn("plan_swap", out)
        # a long run counts too (owner decision, 2026-12-07), by its role
        session.update(link_status=None, role="long", hard_or_long=False)
        with mock.patch.dict("sys.modules", modules):
            out = build(plan_client())
        self.assertEqual(out["plan_swap"]["workout_key"], "20260318-run")
        # low feel only (shorten): no pointer
        modules["checkin"] = fake_checkin(checkin(feel=1))
        with mock.patch.dict("sys.modules", modules):
            self.assertNotIn("plan_swap", build(plan_client()))

    def test_the_pointer_names_only_a_session_a8_can_ease_today(self):
        # 1.3.0 review: plan_swap only for what the weekly review's A8 swaps (a run's quality session or long run,
        # a ride's or a swim's quality session), and only on today's report; the pain table's hard_left is as before
        tracking = fake_tracking()
        tracking.FIRST_ROLES = frozenset({"long", "race", "threshold", "intervals", "mp"})
        tracking.DONE = ("done",)
        modules = {"plan_tracking": tracking, "checkin": fake_checkin(checkin(symptoms="nose_throat"))}
        for sport, role, swap in (
            ("run", "intervals", True),
            ("run", "long", True),
            ("bike", "sweetspot", True),
            ("swim", "threshold", True),
            ("bike", "long", False),
            ("swim", "long", False),
            ("run", "race", False),
        ):
            session = {
                "workout_key": "20260318-run",
                "role": role,
                "sport": sport,
                "hard_or_long": True,
                "link_status": None,
                "garmin_workout_id": None,
            }
            tracking.day_sessions = lambda st, fp, day, *, state="unset", s=session: [copy.deepcopy(s)]
            with self.subTest(sport=sport, role=role), mock.patch.dict("sys.modules", modules):
                out = build(plan_client())
                self.assertEqual("plan_swap" in out, swap)
                self.assertEqual(out["recommendation"], "zone2_or_shorten")  # the cap reads the hard session
                # the same day reported tomorrow: no pointer (A8 eases today's session only)
                later = build(plan_client(), date=DAY, now=NOW + dt.timedelta(days=1))
                self.assertNotIn("plan_swap", later)
                self.assertEqual(later["recommendation"], "zone2_or_shorten")

    def test_plan_swap_key(self):
        swappable = ds.a8_swappable()
        sessions = [
            {"workout_key": "a", "sport": "run", "role": "race"},
            {"workout_key": "b", "sport": "bike", "role": "long"},
            {"workout_key": "c", "sport": "run", "role": "long", "link_status": "partial"},
            {"workout_key": "d", "sport": "swim", "role": "intervals"},
        ]
        self.assertEqual(ds.plan_swap_key(sessions, ("done", "partial"), swappable), "d")
        self.assertEqual(ds.plan_swap_key(sessions, ("done",), swappable), "c")
        self.assertIsNone(ds.plan_swap_key(sessions[:2], ("done",), swappable))
        self.assertIsNone(ds.plan_swap_key(sessions, ("done",), None))
        with mock.patch.dict("sys.modules", {"plan_review": None}):
            self.assertIsNone(ds.a8_swappable())

    def test_logged_pain_is_as_v4_with_the_check_in_switch_on(self):
        modules = {"plan_tracking": fake_tracking(pain=dict(PAIN, extra="dropped"))}
        with mock.patch.dict("sys.modules", dict(modules, checkin=None)):
            off = build(pain_client(hard_today=True), text_format="markdown")
        with mock.patch.dict("sys.modules", dict(modules, checkin=fake_checkin(None))):
            on = build(pain_client(hard_today=True), text_format="markdown")
        self.assertIsNone(on.pop("checkin"))
        self.assertEqual(self.stable(on), self.stable(off))
        self.assertEqual(off["pain_cap"]["source"], "plan_session")
        self.assertEqual([c["source"] for c in off["caps"]], ["plan_session"])

    def test_the_check_in_line_keeps_the_text_within_max_words(self):
        """The worst day of the pain-line test, plus a check-in with every field and two caps."""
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
        }
        status = {
            "kind": "daily_status",
            "date": DAY,
            "level": "red",
            "recommendation": "short_zone2_or_rest",
            "recovery": {"sleep_hhmm": "5:10", "sleep_score": 55, "hrv": 40, "hrv_7d": 55, "rhr": 60, "rhr_7d": 52},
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
            "checkin": checkin(
                feel=1, legs="sore", symptoms="nose_throat", pain=7, pain_location="lower_back", sharp=True
            ),
        }
        ds.apply_caps(status, ds.pain_cap_out(dict(PAIN, pain=7, sharp=True)), status["checkin"])
        text = ds.render_text(status)
        self.assertLessEqual(sc.word_count(text), ds.MAX_WORDS)
        self.assertIn("Check-in: feel 1, legs sore, nose and throat; easy only today", text)
        self.assertIn("Pain 7, lower back, sharp: no hard session today", text)
        self.assertIn("Recommendation:", text)
