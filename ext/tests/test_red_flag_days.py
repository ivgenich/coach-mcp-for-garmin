"""Tests for red_flag_days.py: the marks on each store (memory, the local file, Postgres with
COACH_TEST_DATABASE_URL) and the notes of log_feedback and log_checkin after sharp pain, or a check-in's
chest_fever_aches (1.4.5): the sentence holds for the whole date, across both tools, after a correction and after "no
pain" or "none", and names the right kind; a clear ends it; a store that fails
never fails the answer.

    cd ext && python3 -m unittest discover -s tests -t tests -p test_red_flag_days.py

Standard library only (the Postgres class needs psycopg).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import importlib.util
import json
import logging
import os
import secrets
import tempfile
import unittest

import checkin
import checkin_store as cs
import checkin_tools as ct
import daily_status as ds
import local_db
import plan_store as ps
import plan_tools as pt
import red_flag_days as rfd
import test_deep_tracking_feedback as tf
import tool_errors

DB_URL = os.environ.get("COACH_TEST_DATABASE_URL", "").strip()
HAVE_PSYCOPG = importlib.util.find_spec("psycopg") is not None
UTC = dt.timezone.utc
TODAY = dt.date(2026, 12, 1)
YESTERDAY = TODAY - dt.timedelta(days=1)
PROFILE = "424242"


def days(n):
    return TODAY + dt.timedelta(days=n)


class Contract:
    """What every store's marks do; make() gives (a store that writes, a store that reads the same table)."""

    def setUp(self):
        self.fp, self.other = secrets.token_hex(32), secrets.token_hex(32)
        self.writer, self.reader = self.make()
        self.addCleanup(self.forget)

    def forget(self):
        for fp in (self.fp, self.other):
            for source in rfd.SOURCES:
                self.writer.clear_red_flag(fp, source)

    def test_a_mark_holds_on_the_day_it_was_reported_only(self):
        for day in (YESTERDAY, TODAY, days(1)):  # days(1): tomorrow's session, done a day early
            for source in rfd.SOURCES:
                self.writer.mark_red_flag(self.fp, source, day, TODAY)
            self.assertEqual(self.reader.red_flag_held(self.fp, TODAY), rfd.KINDS)
            for other in (YESTERDAY, days(1), days(2)):
                self.assertEqual(self.reader.red_flag_held(self.fp, other), ())
            self.assertEqual(self.reader.red_flag_held(self.other, TODAY), ())
            for source in rfd.SOURCES:
                self.writer.clear_red_flag(self.fp, source)

    def test_a_later_mark_never_moves_the_report_back(self):
        self.writer.mark_red_flag(self.fp, rfd.SOURCE_DATE, YESTERDAY, TODAY)
        self.writer.mark_red_flag(self.fp, rfd.SOURCE_DATE, YESTERDAY, YESTERDAY)
        self.assertTrue(self.reader.red_flag_held(self.fp, TODAY))

    def test_a_clear_takes_its_own_marks_only(self):
        for source in rfd.SOURCES:
            self.writer.mark_red_flag(self.fp, source, TODAY, TODAY)
        self.writer.mark_red_flag(self.fp, rfd.SOURCE_CHECKIN, YESTERDAY, YESTERDAY)
        self.writer.mark_red_flag(self.other, rfd.SOURCE_CHECKIN, TODAY, TODAY)
        self.writer.clear_red_flag(self.fp, rfd.SOURCE_DATE, TODAY)
        self.writer.clear_red_flag(self.fp, rfd.SOURCE_SESSION, TODAY)
        for source in (rfd.SOURCE_SYMPTOMS, rfd.REFUSED_FEEDBACK, rfd.REFUSED_CHECKIN, rfd.REFUSED_SYMPTOMS):
            self.writer.clear_red_flag(self.fp, source, TODAY)
        self.writer.clear_red_flag(self.fp, rfd.SOURCE_CHECKIN, YESTERDAY)
        self.assertFalse(self.reader.red_flag_held(self.fp, YESTERDAY))
        self.assertTrue(self.reader.red_flag_held(self.fp, TODAY))  # the check-in's of today
        self.writer.clear_red_flag(self.fp, rfd.SOURCE_CHECKIN)
        self.assertFalse(self.reader.red_flag_held(self.fp, TODAY))
        self.assertTrue(self.reader.red_flag_held(self.other, TODAY))

    def test_old_marks_go_with_the_next_mark(self):
        self.writer.mark_red_flag(self.fp, rfd.SOURCE_DATE, TODAY, TODAY)
        self.writer.mark_red_flag(self.fp, rfd.SOURCE_DATE, days(rfd.MARK_DAYS), days(rfd.MARK_DAYS))
        self.assertTrue(self.reader.red_flag_held(self.fp, TODAY))
        self.writer.mark_red_flag(self.fp, rfd.SOURCE_DATE, days(rfd.MARK_DAYS + 1), days(rfd.MARK_DAYS + 1))
        self.assertFalse(self.reader.red_flag_held(self.fp, TODAY))

    def test_each_kind_is_named_and_a_day_holds_both(self):
        self.writer.mark_red_flag(self.fp, rfd.SOURCE_SYMPTOMS, YESTERDAY, TODAY)
        self.assertEqual(self.reader.red_flag_held(self.fp, TODAY), (rfd.KIND_SYMPTOMS,))
        for source in (rfd.SOURCE_SESSION, rfd.SOURCE_DATE, rfd.SOURCE_CHECKIN):
            self.writer.mark_red_flag(self.other, source, TODAY, TODAY)
            self.assertEqual(self.reader.red_flag_held(self.other, TODAY), (rfd.KIND_PAIN,))
        self.writer.mark_red_flag(self.fp, rfd.SOURCE_CHECKIN, TODAY, TODAY)
        self.assertEqual(self.reader.red_flag_held(self.fp, TODAY), rfd.KINDS)
        self.writer.clear_red_flag(self.fp, rfd.SOURCE_SYMPTOMS)
        self.assertEqual(self.reader.red_flag_held(self.fp, TODAY), (rfd.KIND_PAIN,))

    def test_bad_values_are_refused_before_the_store(self):
        for args in ((self.fp[:20], "d", TODAY), (self.fp, "x", TODAY), (self.fp, "d", "2026-12-01")):
            with self.assertRaises(ValueError):
                self.writer.mark_red_flag(*args, TODAY)


class MemoryMarks(Contract, unittest.TestCase):
    def make(self):
        plans, checkins = ps.MemoryPlanStore(), cs.MemoryCheckinStore()
        checkins.meta = plans.meta  # one database: history.meta is shared
        return plans, checkins

    def test_the_other_meta_keys_stay(self):
        self.writer.meta.update({ps.META_SALT: "s", ps.META_ACCOUNT: self.fp})
        self.writer.mark_red_flag(self.fp, rfd.SOURCE_DATE, TODAY, TODAY)
        self.writer.retention(dt.datetime(2027, 6, 1, tzinfo=UTC))
        self.assertEqual(self.writer.meta, {ps.META_SALT: "s", ps.META_ACCOUNT: self.fp})
        self.writer.mark_red_flag(self.fp, rfd.SOURCE_DATE, TODAY, TODAY)
        self.reader.retention(dt.datetime(2027, 6, 1, tzinfo=UTC))
        self.assertEqual(set(self.writer.meta), {ps.META_SALT, ps.META_ACCOUNT})

    def test_a_key_fits_the_meta_table_and_holds_no_pain(self):
        key = rfd.key(self.fp, rfd.SOURCE_DATE, TODAY)
        self.assertRegex(key, r"^[a-z0-9_.:-]{1,64}$")  # 001_history_store.sql's CHECK
        self.assertEqual(key, f"red_flag:2026-12-01:d:{self.fp[:32]}")
        self.assertEqual(len(rfd.key(self.fp, rfd.SOURCE_SYMPTOMS, TODAY)), len(key))

    def test_a_key_of_an_unknown_kind_is_left_alone(self):
        odd = f"red_flag:2026-12-01:q:{self.fp[:32]}"
        self.writer.meta[odd] = "2026-12-01"
        self.assertEqual(self.reader.red_flag_held(self.fp, TODAY), ())
        self.writer.retention(dt.datetime(2027, 6, 1, tzinfo=UTC))
        self.assertIn(odd, self.writer.meta)


class LocalFileMarks(Contract, unittest.TestCase):
    def make(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = local_db.LocalDB(os.path.join(folder.name, "coach.db"))
        self.db = db
        return local_db.SqlitePlanStore(db), local_db.SqliteCheckinStore(db)

    def test_a_restart_keeps_the_mark(self):
        self.writer.mark_red_flag(self.fp, rfd.SOURCE_DATE, TODAY, TODAY)
        self.assertTrue(local_db.SqliteCheckinStore(self.db).red_flag_held(self.fp, TODAY))


@unittest.skipUnless(DB_URL and HAVE_PSYCOPG, "needs psycopg and COACH_TEST_DATABASE_URL (Postgres with pgvector)")
class PgMarks(Contract, unittest.TestCase):
    def make(self):
        checkins = cs.PgCheckinStore(DB_URL)
        checkins.migrate()
        return ps.PgPlanStore(DB_URL), checkins


class Tools(tf.Base):
    """The two real services over one memory database, on Tuesday 1 December."""

    def setUp(self):
        super().setUp()
        self.clock.now = dt.datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
        self.checkins = cs.MemoryCheckinStore(lambda: self.clock.now)
        self.checkins.meta = self.store.meta
        client = type("Client", (), {"get_stats": lambda self, day: {"userProfileId": PROFILE}})()
        self.check = ct.CheckinService(lambda: self.checkins, lambda: self.today, lambda: client)

    def feedback(self, **kw):
        return json.loads(self.svc.feedback(**kw))

    def checkin(self, **kw):
        return json.loads(self.check.log(**kw))

    def holds(self, answer, times=1):
        self.assertTrue(answer["stored"], answer)
        self.assertEqual(answer["note"].count(ds.RED_FLAG_REFERRAL_EN), times)
        for milder in ("no hard session", "easy only", "persists", "add load", "shorter session"):
            self.assertNotIn(milder, answer["note"])

    def ends(self, answer):
        self.assertNotIn(ds.RED_FLAG_REFERRAL_EN, answer["note"])


class Notes(Tools):
    DAY = "2026-12-01"

    def sharp(self, **kw):
        return self.feedback(**{"date": self.DAY, "rpe": 5, "pain": 6, "pain_location": "shin", "sharp": True, **kw})

    def test_no_pain_later_that_day_does_not_end_it(self):
        self.holds(self.sharp())
        self.holds(self.feedback(date=self.DAY, pain_location="calf"))  # a correction of the place
        self.holds(self.feedback(date=self.DAY, pain=0))
        out = self.feedback(date=self.DAY, rpe=3)  # the record itself no longer says sharp
        self.assertEqual((out["pain"], out["sharp"]), (0, False))
        self.assertEqual(out["note"].split(" Sharp")[0], "Feedback for this date stored.")
        self.holds(out)

    def test_it_holds_across_the_tools_and_forms(self):
        self.holds(self.sharp())
        self.holds(self.checkin(feel=4, pain=0))
        out = self.feedback(workout_key="20261202-run", rpe=4)
        self.assertEqual((out["progression_hold"], out["note"]), (False, pt.NOTE_HELD["pain",]))

    def test_from_the_check_in_to_the_feedback(self):
        self.holds(self.checkin(pain=3, pain_location="knee", sharp=True))
        self.holds(self.feedback(date=self.DAY, rpe=4))

    def test_the_next_day_is_a_new_date(self):
        self.sharp()
        self.today, self.clock.now = days(1), self.clock.now + dt.timedelta(days=1)
        self.ends(self.checkin(feel=4, pain=0))
        self.ends(self.feedback(date="2026-12-02", rpe=4))
        self.assertIn(pt.NOTE_DAY_PAIN, self.feedback(date=self.DAY, rpe=4)["note"])  # kept, not reported again

    def test_yesterdays_sharp_pain_corrected_today_gives_the_usual_note(self):
        """The hold ends with the day, in log_feedback as in get_daily_status."""
        self.sharp()
        self.feedback(workout_key="20261202-run", rpe=5, pain=5, pain_location="shin", sharp=True)
        self.today, self.clock.now = days(1), self.clock.now + dt.timedelta(days=1)
        self.ends(self.feedback(date=self.DAY, pain=0))
        self.assertEqual(self.feedback(workout_key="20261202-run", rpe=6)["note"], pt.NOTE_HOLD)
        self.ends(self.feedback(workout_key="20261202-run", pain=0))
        self.assertEqual(self.check.red_flag_held(PROFILE, self.today), ())

    def test_yesterdays_check_in_corrected_or_kept_today_gives_the_usual_note(self):
        """log_checkin too: get_daily_status holds nothing today either."""
        self.checkin(symptoms="chest_fever_aches", pain=5, pain_location="knee", sharp=True)
        self.today, self.clock.now = days(1), self.clock.now + dt.timedelta(days=1)
        kept = self.checkin(date=self.DAY, legs="heavy")
        self.ends(kept)
        self.assertEqual(kept["caps"], ["rest", "no_hard"])
        self.assertIn("get_daily_status advises rest on this date.", kept["note"])
        self.ends(self.checkin(date=self.DAY, symptoms="none", pain=0))
        self.assertEqual(self.check.red_flag_held(PROFILE, self.today), ())
        self.holds(self.checkin(date=self.DAY, symptoms="chest_fever_aches"))  # told today

    def test_the_day_after_the_race_the_date_form_takes_it(self):
        self.store.set_status(self.pid, "finished")
        text = self.svc.feedback(workout_key="20261202-run", rpe=8, pain=6, pain_location="knee", sharp=True)
        self.assertIn("with date", text)
        self.assertIn(ds.RED_FLAG_REFERRAL_EN, text)
        self.holds(self.sharp())

    def test_yesterdays_sharp_pain_reported_again_today_holds_today(self):
        self.sharp()
        self.today, self.clock.now = days(1), self.clock.now + dt.timedelta(days=1)
        self.holds(self.sharp())
        self.assertEqual(self.check.red_flag_held(PROFILE, self.today), ("pain",))
        self.holds(self.checkin(pain=0))
        self.holds(self.feedback(date=self.DAY, pain=0))

    def test_tomorrows_session_done_today_holds_today_only(self):
        key = "20261202-run"  # dated 1 December
        self.today, self.clock.now = YESTERDAY, self.clock.now - dt.timedelta(days=1)
        self.holds(self.feedback(workout_key=key, rpe=5, pain=5, pain_location="shin", sharp=True))
        self.holds(self.checkin(feel=4))
        self.today, self.clock.now = TODAY, self.clock.now + dt.timedelta(days=1)
        self.assertEqual(self.check.red_flag_held(PROFILE, TODAY), ())
        self.ends(self.checkin(feel=4, pain=0))
        self.assertEqual(self.feedback(workout_key=key, rpe=6)["note"], pt.NOTE_HOLD)  # sharp is kept, not reported
        self.assertEqual(self.check.red_flag_held(PROFILE, TODAY), ())

    def test_a_session_logged_today_without_a_mark_holds(self):
        self.store.save_feedback(self.pid, "20261202-run", 5, 6, "shin", True)  # stored today, its mark failed
        self.holds(self.feedback(workout_key="20261202-run", pain=0))

    def test_sharp_pain_told_today_for_yesterday_holds_today(self):
        self.holds(self.sharp(date="2026-11-30"))
        self.holds(self.checkin(feel=4, pain=0))

    def test_a_clear_ends_that_records_mark_only(self):
        self.sharp()
        self.checkin(pain=3, pain_location="knee", sharp=True)
        self.feedback(date=self.DAY, clear=True)
        self.holds(self.feedback(date=self.DAY, rpe=4))  # the check-in said it too
        self.checkin(date=self.DAY, clear=True)
        self.ends(self.feedback(date=self.DAY, rpe=4))
        self.checkin(pain=3, pain_location="knee", sharp=True)
        self.checkin(clear_all=True)
        self.ends(self.checkin(feel=3))
        self.assertEqual([k for k in self.store.meta if k.startswith(rfd.PREFIX)], [])

    def test_an_old_session_corrected_today_is_not_todays_red_flag(self):
        self.feedback(workout_key="20261202-run", rpe=5, pain=5, pain_location="shin", sharp=True)
        self.today = days(9)
        out = self.feedback(workout_key="20261202-run", rpe=6)
        self.assertEqual((out["sharp"], out["note"]), (True, pt.NOTE_HOLD))
        self.holds(self.feedback(workout_key="20261202-run", sharp=True))  # reported now
        self.holds(self.checkin(pain=0))  # so today holds

    def refused(self, text, held=("pain",)):
        """A refusal of a call that told a red flag: it says what was not stored, and gives the sentence once."""
        self.assertTrue(text.startswith("Error: Invalid input: "), text)
        self.assertEqual(text.count(ds.RED_FLAG_REFERRAL_EN), 1)
        group, detail = tool_errors.classify_text(text)[:2]  # what the server keeps of it (launch.py): nothing is cut
        self.assertEqual(group, tool_errors.BAD_INPUT)
        self.assertTrue(text.startswith(tool_errors.bad_input_text(detail)), detail)
        self.assertFalse(detail.endswith("..."), detail)
        self.assertIn(rfd.NOT_STORED_HELD if held else rfd.NOT_STORED, text)
        self.assertEqual(self.check.red_flag_held(PROFILE, self.today), held)

    def test_sharp_pain_with_no_effort_is_refused_and_holds_the_day(self):
        """1.4.6, second pass: such a call left nothing, and the day stayed green."""
        sharp = {"pain": 6, "pain_location": "shin", "sharp": True}
        for form in ({"date": self.DAY}, {"date": "2026-11-30"}, {"workout_key": "20261202-run"}):
            for values in (sharp, {"sharp": True}):
                with self.subTest(form=form, values=values):
                    self.store.meta = self.checkins.meta = {ps.META_ACCOUNT: self.fp, **self.salt()}
                    text = self.svc.feedback(**form, **values)
                    self.refused(text)
                    self.assertIn("needs rpe", text)
                    self.assertIn(pt.NOTE_KEEP_PAIN + ". ", text)
                    self.assertEqual(self.store.day_feedback(self.fp, YESTERDAY, TODAY), [])
                    self.holds(self.checkin(pain=0))

    def salt(self):
        return {k: v for k, v in self.store.meta.items() if not k.startswith(rfd.PREFIX) and k != ps.META_ACCOUNT}

    def test_with_the_check_in_on_the_refusal_names_log_checkin(self):
        self.addCleanup(checkin.configure, None)
        checkin.configure(lambda account, day: None)
        text = self.svc.feedback(date=self.DAY, pain=6, pain_location="shin", sharp=True)
        self.assertIn("Store the pain now with log_checkin", text)
        self.assertLess(text.index("log_checkin"), text.index(ds.RED_FLAG_REFERRAL_EN))

    def test_a_refusal_without_a_red_flag_is_as_before(self):
        for values in ({"pain": 6, "pain_location": "shin"}, {"pain": 6, "pain_location": "shin", "sharp": False}):
            self.assertNotIn(ds.RED_FLAG_REFERRAL_EN, self.svc.feedback(date=self.DAY, **values))
        self.assertNotIn(ds.RED_FLAG_REFERRAL_EN, self.check.log(pain=6))
        self.assertEqual(self.check.red_flag_held(PROFILE, self.today), ())

    def test_sharp_beside_pain_0_is_refused_with_the_sentence_and_no_mark(self):
        self.refused(self.svc.feedback(date=self.DAY, rpe=4, pain=0, sharp=True), held=())
        self.refused(self.check.log(pain=0, sharp=True), held=())

    def test_a_mark_that_fails_is_not_claimed(self):
        self.store.mark_red_flag = None
        text = self.svc.feedback(date=self.DAY, pain=6, pain_location="shin", sharp=True)
        self.refused(text, held=())

    def test_a_check_in_without_the_parts_of_its_pain_holds_the_day(self):
        self.refused(self.check.log(sharp=True))
        self.assertEqual(self.checkins.checkins(self.fp, TODAY, TODAY), [])

    def test_a_clear_ends_the_mark_of_a_refused_call(self):
        self.svc.feedback(date=self.DAY, pain=6, pain_location="shin", sharp=True)
        self.feedback(date=self.DAY, clear=True)
        self.ends(self.checkin(feel=3))

    def marks(self):
        return [k for k in self.store.meta if k.startswith(rfd.PREFIX)]

    def test_a_clear_by_date_undoes_a_refused_plan_session(self):
        """1.4.6, third pass: no record exists, and such a mark held until midnight whatever was cleared."""
        sharp = {"pain": 6, "pain_location": "shin", "sharp": True}
        # the session is of 1 December; a clear takes the session's date, or today's for one of tomorrow or longer ago
        for today, day in ((TODAY, TODAY), (days(1), TODAY), (YESTERDAY, YESTERDAY), (days(9), days(9))):
            with self.subTest(today=today):
                self.today, self.clock.now = today, dt.datetime.combine(today, dt.time(9), UTC)
                self.refused(self.svc.feedback(workout_key="20261202-run", **sharp))
                out = self.feedback(date=day.isoformat(), clear=True)
                self.assertEqual(out["cleared"], False)
                self.assertEqual(out["note"], "No feedback was stored for this date. " + ds.RED_FLAG_GONE)
                self.assertEqual(self.marks(), [])

    def test_a_clear_that_leaves_the_flag_says_so(self):
        sharp = {"pain": 6, "pain_location": "shin", "sharp": True}
        self.svc.feedback(date="2026-11-30", **sharp)  # refused, for yesterday
        out = self.feedback(date=self.DAY, clear=True)
        self.assertEqual(out["note"], "No feedback was stored for this date. " + ds.RED_FLAG_HELD["pain",])
        self.sharp()
        out = self.feedback(date=self.DAY, clear=True)
        self.assertEqual((out["cleared"], out["note"]), (True, pt.NOTE_DAY_CLEARED + " " + ds.RED_FLAG_HELD["pain",]))
        out = self.checkin(date=self.DAY, clear=True)
        self.assertEqual(out["note"], "No check-in was stored for this date. " + ds.RED_FLAG_HELD["pain",])
        self.assertIn(ds.RED_FLAG_HELD["pain",], self.checkin(clear_all=True)["note"])
        out = self.feedback(date="2026-11-30", clear=True)
        self.assertEqual(out["note"], "No feedback was stored for this date. " + ds.RED_FLAG_GONE)
        self.assertEqual(self.feedback(date="2026-11-30", clear=True)["note"], pt.NOTE_DAY_NOTHING)

    def test_a_clear_when_the_marks_cannot_be_read_claims_nothing(self):
        self.sharp()
        self.store.red_flag_held = lambda *a: (_ for _ in ()).throw(ps.StoreError("down"))
        out = self.feedback(date=self.DAY, clear=True)
        self.assertEqual(out["note"], pt.NOTE_DAY_CLEARED + " " + ds.UNCHECKED_NOTE_EN)

    def test_a_clear_keeps_the_flag_of_another_record(self):
        """A stored plan session, a stored date and a stored check-in: each only by its own tool, the session never."""
        sharp = {"pain": 6, "pain_location": "shin", "sharp": True}
        self.svc.feedback(workout_key="20261202-run", **sharp)  # refused, then stored with its effort
        self.holds(self.feedback(workout_key="20261202-run", rpe=5, **sharp))
        self.assertIn(ds.RED_FLAG_HELD["pain",], self.feedback(date=self.DAY, clear=True)["note"])
        self.assertIn(ds.RED_FLAG_HELD["pain",], self.checkin(clear_all=True)["note"])
        self.assertEqual(len(self.marks()), 1)
        self.store.clear_red_flag(self.fp, rfd.SOURCE_SESSION)
        self.refused(self.check.log(sharp=True))
        self.assertIn(ds.RED_FLAG_HELD["pain",], self.feedback(date=self.DAY, clear=True)["note"])
        self.assertIn(ds.RED_FLAG_GONE, self.checkin(date=self.DAY, clear=True)["note"])

    def test_a_refused_check_in_is_undone_by_its_clears(self):
        for clear in ({"date": self.DAY, "clear": True}, {"clear_all": True}):
            self.refused(self.check.log(symptoms="chest_fever_aches", sharp=True), held=("pain", "symptoms"))
            self.assertIn(ds.RED_FLAG_GONE, self.checkin(**clear)["note"])
            self.assertEqual(self.marks(), [])

    def test_no_pain_never_lifts_the_mark_of_a_refused_call(self):
        self.refused(self.svc.feedback(workout_key="20261202-run", sharp=True))
        self.refused(self.check.log(symptoms="chest_fever_aches", pain=5), held=("pain", "symptoms"))
        self.holds(self.feedback(workout_key="20261202-run", rpe=4, pain=0))
        self.holds(self.feedback(date=self.DAY, rpe=4, pain=0))
        self.holds(self.checkin(symptoms="none", pain=0))
        self.assertEqual(self.check.red_flag_held(PROFILE, TODAY), ("pain", "symptoms"))

    def test_sharp_pain_with_a_value_that_cannot_be_stored_holds_the_day(self):
        bad = (
            {"pain": 11, "pain_location": "shin"},
            {"pain": "5", "pain_location": "shin"},
            {"pain": 5, "pain_location": "thigh"},
        )
        for values in bad:
            for form in ({"date": self.DAY}, {"date": "2026-11-30"}, {"workout_key": "20261202-run"}, None):
                with self.subTest(form=form, values=values):
                    for mark in self.marks():
                        del self.store.meta[mark]
                    call = {"sharp": True, **values}
                    text = self.check.log(**call) if form is None else self.svc.feedback(rpe=5, **form, **call)
                    self.refused(text)
                    self.assertIn("pain_location must be" if values["pain"] == 5 else "pain must be", text)
        self.assertEqual(self.store.day_feedback(self.fp, YESTERDAY, TODAY), [])
        self.refused(self.svc.feedback(date=self.DAY, rpe=11, pain=5, pain_location="shin", sharp=True))
        self.refused(self.check.log(symptoms="chest_fever_aches", feel=9), held=("pain", "symptoms"))

    def test_a_bad_value_with_a_bad_date_or_session_leaves_no_mark(self):
        bad = {"pain": 11, "pain_location": "shin", "sharp": True}
        for form in ({"date": "2026-11-01"}, {"date": "x"}, {"workout_key": "20270101-run"}, {"workout_key": "x"}):
            self.assertIn("Invalid input", self.svc.feedback(rpe=5, **form, **bad))
        for form in ({"date": "2026-11-01"}, {"date": self.DAY, "clear": True}, {"clear_all": True}):
            self.assertIn("Invalid input", self.check.log(**form, **bad))
        self.assertNotIn(ds.RED_FLAG_REFERRAL_EN, self.svc.feedback(date=self.DAY, pain=11, sharp=False))
        self.assertEqual(self.marks(), [])

    def test_a_bad_value_with_a_store_that_fails_answers(self):
        self.check._store = lambda: (_ for _ in ()).throw(ps.StoreError("SECRET-ROW"))
        with self.assertLogs("garmin_ext.checkin", "WARNING"):
            self.assertNotIn("SECRET", self.check.log(pain=11, sharp=True))

    def test_a_form_that_stored_nothing_gives_the_sentence(self):
        sharp = {"pain": 6, "pain_location": "shin", "sharp": True}
        cases = (
            (sharp, ds.RED_FLAG_STORED),
            ({"symptoms": "chest_fever_aches"}, ds.RED_FLAG_STORED_SYMPTOMS),
            ({"feel": 2}, ""),
        )
        for answer, note in (
            ("declined", ct.NOTE_DECLINED),
            (ct.NO_ANSWER, ct.NOTE_NO_ANSWER),
            (None, ct.NOTE_NO_ANSWER),
        ):

            async def confirm(ctx, _answer=answer, **kw):
                return _answer

            self.check._confirm = confirm
            for given, said in cases:
                with self.subTest(answer=answer, given=given):
                    out = json.loads(asyncio.run(self.check.log_confirmed(None, **given)))
                    self.assertEqual((out["stored"], out["approved"]), (False, False))
                    self.assertEqual(out["note"], (note + " " + said).strip())
                    self.assertIn("nothing was stored", out["note"])
        self.assertEqual(self.checkins.checkins(self.fp, TODAY, TODAY), [])

    def test_garmin_naming_no_account_is_not_checked_not_none(self):
        """The account is recorded, so a mark can be stored for it: the reader may not answer "none"."""
        self.sharp()
        unnamed = type("Client", (), {"get_stats": lambda self, day: {}})()
        check = ct.CheckinService(lambda: self.checkins, lambda: self.today, lambda: unnamed)
        with self.assertRaises(checkin.CheckinUnavailable):
            check.red_flag_held(None, self.today)
        del self.checkins.meta[ps.META_ACCOUNT]
        self.assertEqual(check.red_flag_held(None, self.today), ())  # no account anywhere: nothing can be stored

    def test_a_record_from_before_the_marks_holds(self):
        self.store.save_day_feedback(self.fp, TODAY, 5, 6, "shin", True)  # 1.4.4 stored it: no mark
        self.holds(self.feedback(date=self.DAY, pain=0))
        self.holds(self.feedback(date=self.DAY, rpe=4))

    def test_a_store_without_marks_or_that_fails_still_answers(self):
        def broken(*args, **kwargs):
            raise ps.StoreError("SECRET-ROW")

        self.store.mark_red_flag = self.store.red_flag_held = self.checkins.red_flag_held = broken
        logger = logging.getLogger("garmin_ext.plans")
        logger.propagate = True
        self.assertRaises(checkin.CheckinUnavailable, self.check.red_flag_held, PROFILE, TODAY)  # not "none"
        with self.assertLogs("garmin_ext.plans", "WARNING") as logs:
            self.holds(self.sharp())
            self.holds(self.feedback(date=self.DAY, rpe=4))  # the stored record still says it
            self.holds(self.feedback(date=self.DAY, pain=0))  # and so does the record this call replaced
            self.ends(self.feedback(date=self.DAY, rpe=5))
        self.assertEqual(
            set(logs.output),
            {
                "WARNING:garmin_ext.plans:red flag days: the mark could not be written (StoreError)",
                "WARNING:garmin_ext.plans:red flag days: the marks could not be read (StoreError)",
            },
        )
        self.store.mark_red_flag = None
        self.holds(self.sharp())

    def test_the_symptom_note_follows_the_record_and_names_no_symptom(self):
        self.holds(self.checkin(symptoms="chest_fever_aches"))
        self.holds(self.checkin(feel=2))
        for text in (ds.RED_FLAG_STORED_SYMPTOMS, ds.RED_FLAG_HELD["symptoms",], ds.RED_FLAG_DAY_EN["symptoms",]):
            for word in ("chest", "fever", "aches", "tired", "red flag", "pain"):
                self.assertNotIn(word, text.lower())

    def test_corrected_symptoms_hold_in_every_form_and_a_clear_ends_them(self):
        for milder in ("none", "nose_throat"):
            self.checkin(symptoms="chest_fever_aches")
            out = self.checkin(symptoms=milder)
            self.holds(out)
            self.assertIn(ds.RED_FLAG_HELD["symptoms",], out["note"])
            self.assertIn(pt.NOTE_DAY_HELD["symptoms",], self.feedback(date=self.DAY, rpe=4)["note"])
            session = self.feedback(workout_key="20261202-run", rpe=4)
            self.assertEqual((session["progression_hold"], session["note"]), (False, pt.NOTE_HELD["symptoms",]))
            self.assertEqual(self.check.red_flag_held(PROFILE, TODAY), ("symptoms",))
            self.feedback(date=self.DAY, clear=True)  # another record: the check-in's mark stays
            self.holds(self.checkin(feel=3))
            self.checkin(date=self.DAY, clear=True)
            self.assertEqual(self.check.red_flag_held(PROFILE, TODAY), ())
            self.ends(self.checkin(feel=3))
        self.checkin(symptoms="chest_fever_aches", pain=3, pain_location="knee", sharp=True)
        self.checkin(clear_all=True)
        self.assertEqual([k for k in self.store.meta if k.startswith(rfd.PREFIX)], [])

    def test_a_day_with_both_names_both(self):
        both = ("pain", "symptoms")
        self.checkin(symptoms="chest_fever_aches")
        self.checkin(symptoms="none")
        self.assertIn(pt.NOTE_DAY_HELD[both], self.sharp()["note"])
        out = self.checkin(symptoms="chest_fever_aches")  # said again: the pain of the other record is still named
        self.assertIn(ds.RED_FLAG_HELD[both], out["note"])
        self.assertEqual(self.feedback(workout_key="20261202-run", rpe=4)["note"], pt.NOTE_HELD[both])

    def test_symptoms_stored_before_the_marks_hold_when_corrected(self):
        self.checkins.save(self.fp, TODAY, {"symptoms": "chest_fever_aches"})  # 1.4.4 stored it: no mark
        self.holds(self.checkin(symptoms="none"))
        self.holds(self.checkin(feel=4))

    def test_the_day_after_corrected_symptoms_is_a_new_date(self):
        self.checkin(symptoms="chest_fever_aches")
        self.checkin(symptoms="none")
        self.today = days(1)
        self.ends(self.checkin(feel=4))


if __name__ == "__main__":
    unittest.main()
