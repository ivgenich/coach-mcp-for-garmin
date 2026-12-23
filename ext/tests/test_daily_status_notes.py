"""Tests for the fixed notes of get_daily_status (daily_status/notes.py, 1.4.5): the race-day sentence,
the red-flag sentence of a day with sharp pain, the symptom sentence, and that no note changes a decision.

    cd ext && python3 -m unittest discover -s tests -t tests -p test_daily_status_notes.py

Standard library only (the property test needs Hypothesis).
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import time
import unittest

from test_daily_status_support import (
    DAY,
    NEXT,
    SESSION,
    build,
    checkin,
    fake_checkin,
    fake_tracking,
    hard_today,
    plan_client,
    setUpModule as setUpModule,
    stable,
    tearDownModule as tearDownModule,
)
from unittest import mock

import daily_status as ds
import status_common as sc
from test_hyp_support import given, HAVE_HYPOTHESIS, HealthCheck, NEEDS_HYPOTHESIS, settings, st

DECIDED = ("rules_version", "level", "level_en", "level_reason", "flags", "in_range", "recommendation", "caps")


def race(days, letter="A", **kw):
    date = dt.date.fromisoformat(DAY) + dt.timedelta(days=days)
    return {"race": letter, "date": date.isoformat(), "days_to": days, **kw}


def tracking(races, session=SESSION, **kw):
    """fake_tracking with a plan_context that names these races."""
    mod = fake_tracking(session=session, **kw)
    context = {"week": 16, "weeks": 16, "phase": "taper", "week_kind": "race", "races": races, "last_pain": None}
    mod.plan_context = lambda store, fp, day, *, state="unset": copy.deepcopy(context)
    return mod


class Case(unittest.TestCase):
    def status(self, plans=None, morning=None, client=None, **kw):
        modules = {
            "plan_tracking": plans or fake_tracking(store=None),
            "checkin": morning or fake_checkin(enabled=False),
        }
        with mock.patch.dict("sys.modules", modules):
            return build(client or plan_client(), **kw)


class RaceNote(Case):
    def test_on_race_day_and_the_day_before(self):
        for days in (0, 1):
            with self.subTest(days=days):
                out = self.status(tracking([race(days)]))
                note = {"race": "A", "date": (DAY, NEXT)[days], "days_to": days, "note_en": ds.RACE_NOTE_EN}
                self.assertEqual(out["race_note"], note)

    def test_not_on_any_other_day(self):
        for races in ([], [race(2)], [race(21), race(60, "B", kind="tune_up")]):
            with self.subTest(races=races):
                self.assertNotIn("race_note", self.status(tracking(races)))

    def test_the_day_before_is_often_a_rest_day(self):
        """No session on the date: no plan_context in the answer (as before), the note all the same."""
        out = self.status(tracking([race(1)], session=None))
        self.assertNotIn("plan_context", out)
        self.assertEqual(out["race_note"]["days_to"], 1)

    def test_a_b_race_counts_and_the_nearer_race_wins(self):
        out = self.status(tracking([race(0, "B", kind="tune_up"), race(1)]))
        self.assertEqual((out["race_note"]["race"], out["race_note"]["days_to"]), ("B", 0))
        self.assertEqual(ds.race_note([race(0, "B"), race(0)])["race"], "A")

    def test_no_plan_no_switch_or_a_failing_store_is_no_note(self):
        for plans in (
            None,
            tracking([race(0)], store=None),
            tracking([race(0)], account=None),
            tracking([race(0)], raise_in="refresh_links"),
        ):
            with self.subTest(plans=plans):
                self.assertNotIn("race_note", self.status(plans))
        self.assertNotIn("race_note", self.status(tracking([race(0)]), key_mode=True))

    def test_the_decisions_and_every_other_field_stay(self):
        plain = self.status(tracking([]), client=hard_today())
        out = self.status(tracking([race(0)]), client=hard_today())
        for key in DECIDED:
            self.assertEqual(out.get(key), plain.get(key), key)
        rest = {k: v for k, v in json.loads(stable(out)).items() if k not in ("race_note", "plan_context")}
        self.assertEqual(rest, {k: v for k, v in json.loads(stable(plain)).items() if k != "plan_context"})

    def test_a_red_flag_symptom_comes_first_and_whole(self):
        """Race day with chest, fever or aches in the check-in: rest and the whole referral sentence, then the race note."""
        out = self.status(tracking([race(0)]), fake_checkin(checkin(symptoms="chest_fever_aches")), hard_today())
        self.assertEqual((out["recommendation"], out["rules_version"]), ("rest", 5))
        text = sc.compact_json(out)
        self.assertLess(text.index(ds.RED_FLAG_REFERRAL_EN), text.index(ds.RACE_NOTE_EN))
        self.assertIn("red flag, a symptom or logged pain still comes first", ds.RACE_NOTE_EN)

    def test_the_text_holds_the_whole_sentence_on_top_of_the_limit(self):
        plain = self.status(tracking([]), client=hard_today(), text_format="markdown")["text"]
        text = self.status(tracking([race(1)]), client=hard_today(), text_format="markdown")["text"]
        self.assertIn(sc.md_escape(ds.RACE_NOTE_EN), text)
        self.assertEqual(text.replace("- " + sc.md_escape(ds.RACE_NOTE_EN) + "\n", ""), plain)

    def test_the_sentence_gives_no_number_and_no_pacing(self):
        self.assertNotRegex(ds.RACE_NOTE_EN, r"[0-9]")
        for word in ("pace", "start slow", "effort", "heart", "recover", "go hard", "you can", "should"):
            self.assertNotIn(word, ds.RACE_NOTE_EN.lower())


def morning(record=None, earlier=(), held=(), fail=False):
    """fake_checkin with the second read's two calls."""
    mod = fake_checkin(record, unavailable=True)
    mod.CARRY_DAYS = 7
    mod.checkins_between = lambda account, start, end: copy.deepcopy(earlier if earlier is None else list(earlier))

    def red_flag_held(account, day):
        mod.calls.append(("red_flag_held", day))
        if fail:
            raise mod.CheckinUnavailable("SECRET-ROW")
        return held

    mod.red_flag_held = red_flag_held
    mod.rules_v6_mode, mod.RULES_V6_SHADOW = lambda: "off", "shadow"
    return mod


def ago(days, **answers):
    date = dt.date.fromisoformat(DAY) - dt.timedelta(days=days)
    return dict(checkin(**answers), date=date.isoformat())


class MarkedStore:
    """A plan store that only knows the marks."""

    def __init__(self, held):
        self.held = held

    def red_flag_held(self, account, day):
        if isinstance(self.held, Exception):
            raise self.held
        return self.held


class RedFlagDay(Case):
    """Sharp pain logged today: the referral sentence, whatever was logged after it."""

    def test_a_mark_of_either_store_gives_the_sentence_and_changes_no_decision(self):
        plain = self.status(tracking([]), morning(checkin(pain=0, pain_location="none", sharp=False)), hard_today())
        self.assertNotIn("red_flag_note", plain)
        for plans, read in (
            (tracking([], store=MarkedStore(("pain",))), morning(checkin(pain=0, pain_location="none", sharp=False))),
            (tracking([]), morning(checkin(pain=0, pain_location="none", sharp=False), held=("pain",))),
        ):
            out = self.status(plans, read, hard_today())
            self.assertEqual(out["red_flag_note"], "Sharp pain was logged today. " + ds.RED_FLAG_REFERRAL_EN)
            for key in DECIDED:
                self.assertEqual(out.get(key), plain.get(key), key)

    def test_the_stored_records_of_today_give_it_without_a_mark(self):
        out = self.status(morning=morning(checkin(pain=3, pain_location="knee", sharp=True)))
        self.assertIn("red_flag_note", out)
        pain = {"date": DAY, "pain": 2, "pain_location": "knee", "sharp": True, "hard_left": False}
        self.assertIn("red_flag_note", self.status(tracking([], day_pain=pain)))
        yesterday = dict(pain, date=ago(1)["date"])  # the pain cap still acts; the sentence was yesterday's
        self.assertNotIn("red_flag_note", self.status(tracking([], day_pain=yesterday)))

    def test_on_race_day_it_comes_first_and_whole(self):
        out = self.status(tracking([race(0)], store=MarkedStore(("pain",))), text_format="markdown")
        keys = list(out)
        self.assertEqual(keys.index("red_flag_note") + 1, keys.index("level"))  # before any softer advice
        self.assertLess(keys.index("recommendation_en"), keys.index("race_note"))
        self.assertIn(ds.RED_FLAG_REFERRAL_EN, out["red_flag_note"])
        lines = [line for line in out["text"].split("\n") if line.startswith("- ")]
        self.assertEqual(lines[0], "- " + sc.md_escape(out["red_flag_note"]))
        self.assertIn("- " + sc.md_escape(ds.RACE_NOTE_EN), lines)

    def test_the_text_has_no_recommendation_line_under_the_sentence(self):
        marked = tracking([], store=MarkedStore(("pain",)))
        read = morning(checkin(pain=0, pain_location="none", sharp=False))
        plain = self.status(tracking([]), read, hard_today(), text_format="markdown")
        self.assertIn("Recommendation:", plain["text"])  # a day without the sentence keeps its line
        out = self.status(marked, read, hard_today(), text_format="markdown")
        self.assertIn("red_flag_note", out)
        self.assertNotIn("Recommendation", out["text"])
        for key in ("recommendation", "recommendation_en", "recommendation_uncapped"):
            self.assertEqual(out.get(key), plain.get(key), key)  # the answer's fields stay

    def test_a_rest_cap_says_it_already(self):
        read = morning(checkin(symptoms="chest_fever_aches"), held=("symptoms",))
        out = self.status(tracking([race(0)]), read)
        self.assertNotIn("red_flag_note", out)
        self.assertEqual(sc.compact_json(out).count(ds.RED_FLAG_REFERRAL_EN), 1)
        out = self.status(tracking([race(0)]), read, text_format="markdown")  # the text shows no cap's advice
        self.assertEqual(out["text"].count(sc.md_escape(ds.RED_FLAG_REFERRAL_EN)), 1)
        lines = [line for line in out["text"].split("\n") if line.startswith("- ")]
        self.assertEqual(lines[0], "- " + sc.md_escape(ds.RED_FLAG_REFERRAL_EN))
        self.assertLessEqual(lines.index("- " + sc.md_escape(ds.RACE_NOTE_EN)), len(lines))

    def test_symptoms_corrected_later_that_day_keep_the_sentence_and_name_the_right_kind(self):
        for symptoms in ("none", "nose_throat"):
            record = checkin(symptoms=symptoms)
            plain = self.status(morning=morning(record))
            for stores, held, start in (
                ((), ("symptoms",), "Symptoms that mean rest were logged today. "),
                (("pain",), ("symptoms",), "Sharp pain and symptoms that mean rest were logged today. "),
                (
                    ("pain", "symptoms"),
                    ("pain", "symptoms"),
                    "Sharp pain and symptoms that mean rest were logged today. ",
                ),
            ):
                with self.subTest(symptoms=symptoms, stores=stores, held=held):
                    out = self.status(tracking([], store=MarkedStore(stores)), morning(record, held=held))
                    self.assertEqual(out["red_flag_note"], start + ds.RED_FLAG_REFERRAL_EN)
                    self.assertNotIn("symptom_note", out)
                    for key in DECIDED:
                        self.assertEqual(out.get(key), plain.get(key), key)
        sharp = checkin(symptoms="none", pain=3, pain_location="knee", sharp=True)  # its own sharp pain has no mark
        out = self.status(morning=morning(sharp, held=("symptoms",)))
        self.assertEqual(out["red_flag_note"], ds.RED_FLAG_DAY_EN["pain", "symptoms"])

    def test_the_two_notes_never_speak_of_symptoms_together(self):
        """Yesterday's symptoms told today: "skip training", not also "today's advice does not count them"."""
        earlier = [ago(1, symptoms="chest_fever_aches")]
        self.assertIn("symptom_note", self.status(morning=morning(None, earlier)))
        self.assertIn("symptom_note", self.status(morning=morning(None, earlier, held=("pain",))))
        out = self.status(morning=morning(None, earlier, held=("symptoms",)))
        self.assertIn("red_flag_note", out)
        self.assertNotIn("symptom_note", out)

    def test_an_older_report_and_a_failing_store(self):
        read = morning(held=("pain",))
        out = self.status(tracking([], store=MarkedStore(("pain",))), read, date=ago(1)["date"])
        self.assertNotIn("red_flag_note", out)
        self.assertNotIn("red_flag_held", [c[0] for c in read.calls])
        with self.assertLogs(ds.log, "WARNING") as logs:
            out = self.status(tracking([], store=MarkedStore(ValueError("SECRET-ROW"))), morning(fail=True))
        self.assertNotIn("red_flag_note", out)
        self.assertNotIn("SECRET", "".join(logs.output))

    def unread(self, out):
        self.assertNotIn("red_flag_note", out)  # a failure is no red flag
        self.assertEqual((out["unchecked_note"], out["missing"][-1]), (ds.UNCHECKED_NOTE_EN, ds.MISSING_MARKS))

    def test_marks_that_could_not_be_read_are_named(self):
        record = checkin(pain=0, pain_location="none", sharp=False)
        plain = self.status(morning=morning(record), client=hard_today())
        broken = MarkedStore(ValueError("SECRET-ROW"))
        for plans, read in (
            (None, morning(record, fail=True)),
            (tracking([], store=broken), None),
            (tracking([], store=broken), morning(record, fail=True)),
            (None, fake_checkin(record, raise_in="checkin_for", unavailable=True)),
        ):
            with self.assertLogs(ds.log, "WARNING") as logs:
                out = self.status(plans, read, hard_today(), text_format="markdown")
            self.unread(out)
            self.assertIn("- " + sc.md_escape(ds.UNCHECKED_NOTE_EN), out["text"].split("\n"))
            self.assertNotIn("SECRET", "".join(logs.output))
            for key in DECIDED:
                self.assertEqual(out.get(key), plain.get(key), key)

    def test_one_read_that_answers_is_enough(self):
        broken = MarkedStore(ValueError("SECRET-ROW"))
        for held in ((), ("pain",)):
            for plans, read in (
                (tracking([], store=broken), morning(held=held)),
                (tracking([], store=MarkedStore(held)), morning(fail=True)),
            ):
                with self.assertLogs(ds.log, "WARNING"):
                    out = self.status(plans, read)
                self.assertEqual("red_flag_note" in out, bool(held))
                self.assertNotIn("unchecked_note", out)
                self.assertNotIn(ds.MISSING_MARKS, out["missing"])

    def test_nothing_is_named_when_the_sentence_stands_or_no_log_tool_is_on(self):
        for record in (checkin(symptoms="chest_fever_aches"), checkin(pain=3, pain_location="knee", sharp=True)):
            with self.assertLogs(ds.log, "WARNING"):
                out = self.status(morning=morning(record, fail=True))
            self.assertEqual(sc.compact_json(out).count(ds.RED_FLAG_REFERRAL_EN), 1)
            self.assertNotIn("unchecked_note", out)
        self.assertNotIn("unchecked_note", self.status())
        self.assertNotIn("unchecked_note", self.status(morning=morning(fail=True), date=ago(1)["date"]))

    def test_todays_report_waits_for_the_marks_as_long_as_for_the_plan(self):
        read = morning(checkin(pain=0, pain_location="none", sharp=False), held=("pain",))
        quick = read.red_flag_held
        read.red_flag_held = lambda *args: (time.sleep(0.3), quick(*args))[1]
        with mock.patch("daily_status.finish.SHADOW_TIMEOUT_S", 0.05):
            self.assertIn("red_flag_note", self.status(morning=read))
        with mock.patch("daily_status.finish.PLAN_TIMEOUT_S", 0.05), self.assertLogs(ds.log, "WARNING"):
            self.unread(self.status(morning=read))

    def test_a_session_of_today_logged_yesterday_is_not_logged_today(self):
        now = dt.datetime(2026, 3, 18, 9, 0, tzinfo=dt.timezone.utc)
        for back, there in ((0, True), (1, False)):
            plans = tracking([], store=MarkedStore(()))
            pain = {"workout_key": "20260318-run", "date": DAY, "pain": 5, "pain_location": "shin", "sharp": True}
            pain.update(role="quality", sport="run", hard_left=False, created_at=now - dt.timedelta(days=back))
            plans.recent_pain = lambda *args, pain=pain, **kw: dict(pain)
            out = self.status(plans, now=now)
            self.assertEqual(("red_flag_note" in out, "pain_cap" in out), (there, True))
            self.assertNotIn("created_at", out["pain_cap"])

    def test_midnight_is_the_report_time_zones(self):
        """One instant, 23:30 UTC on the 17th: in Athens it is already the 18th. Today, and so the mark read, is the
        zone's date."""
        now = dt.datetime(2026, 3, 17, 23, 30, tzinfo=dt.timezone.utc)
        for tz, today in (("Europe/Athens", DAY), ("Etc/UTC", ago(1)["date"])):
            read = morning(held=("pain",))
            out = self.status(morning=read, tz=tz, now=now)
            self.assertEqual((out["date"], "red_flag_note" in out), (today, True))
            self.assertEqual([c[1].isoformat() for c in read.calls if c[0] == "red_flag_held"], [today])


class SymptomNote(Case):
    def note(self, earlier, record=None):
        return self.status(morning=morning(record, earlier)).get("symptom_note")

    def test_three_days_after_the_check_in(self):
        for days, there in ((1, True), (2, True), (3, True), (4, False)):
            for symptoms in ("nose_throat", "chest_fever_aches"):
                with self.subTest(days=days, symptoms=symptoms):
                    note = self.note([ago(days, symptoms=symptoms)])
                    want = ds.SYMPTOM_NOTE_EN.format(date=ago(days)["date"]) if there else None
                    self.assertEqual(note, want)

    def test_a_later_answer_ends_it_and_a_field_left_out_does_not(self):
        sick = ago(3, symptoms="chest_fever_aches")
        self.assertIsNone(self.note([sick, ago(1, symptoms="none")]))
        self.assertIsNone(self.note([ago(1, symptoms="none"), sick]))  # any order
        self.assertIn(sick["date"], self.note([sick, ago(1, feel=4)]))
        self.assertIsNone(self.note([sick], checkin(symptoms="none")))
        self.assertIsNone(self.note([sick], checkin(symptoms="nose_throat")))  # today's cap speaks
        self.assertIn(sick["date"], self.note([sick], checkin(feel=4)))

    def test_no_rows_a_bad_row_or_no_span_is_no_note(self):
        for earlier in ([], None, ["x", {"date": "bad", "symptoms": "nose_throat"}, {"symptoms": ["nose_throat"]}]):
            with self.subTest(earlier=earlier):
                self.assertIsNone(self.note(earlier))
        self.assertNotIn("symptom_note", self.status())  # the check-in switched off
        read = morning(None, [ago(1, symptoms="nose_throat")])
        self.assertNotIn("symptom_note", self.status(morning=read, date=ago(1)["date"]))

    def test_it_caps_nothing_and_names_no_symptom(self):
        plain = self.status(morning=morning(), client=hard_today())
        out = self.status(morning=morning(None, [ago(1, symptoms="chest_fever_aches")]), client=hard_today())
        for key in DECIDED:
            self.assertEqual(out.get(key), plain.get(key), key)
        for word in ("chest", "fever", "aches", "nose", "throat", "sick", "ill"):
            self.assertNotRegex(ds.SYMPTOM_NOTE_EN.lower(), rf"\b{word}\b")


@unittest.skipUnless(HAVE_HYPOTHESIS, NEEDS_HYPOTHESIS)
class NotesDecideNothing(unittest.TestCase):
    @settings(
        max_examples=100, deadline=None, derandomize=True, database=None, suppress_health_check=[HealthCheck.too_slow]
    )
    @given(
        st.dictionaries(
            st.sampled_from(DECIDED + ("recommendation_en", "today", "plan_context", "pain_cap")), st.integers()
        ),
        st.dictionaries(st.sampled_from(ds.NOTE_KEYS), st.none() | st.text(min_size=1, max_size=5)),
    )
    def test_put_notes_adds_its_keys_and_moves_nothing(self, status, notes):
        before = copy.deepcopy(status)
        ds.put_notes(status, notes)
        self.assertEqual([(k, v) for k, v in status.items() if k not in ds.NOTE_KEYS], list(before.items()))
        self.assertEqual(
            [(k, status[k]) for k in status if k in ds.NOTE_KEYS],
            [(k, notes[k]) for k in ds.NOTE_KEYS if notes.get(k) is not None],
        )
        json.dumps(status)


if __name__ == "__main__":
    unittest.main()
