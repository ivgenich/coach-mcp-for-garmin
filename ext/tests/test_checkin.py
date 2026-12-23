"""Tests for checkin.py and checkin_store.MemoryCheckinStore: the check-in's fields and checks, the merge of a
correction, the read-back, the caps, the dates, the 90 days on write and read, the account binding, the
migration file and checkin_for (1.3.0, CHECKIN=on), and daily rules v6's carry-over (1.4.2, in shadow).

    cd ext && python -m unittest discover -s tests -t tests -p test_checkin.py

Standard library only.
"""

from __future__ import annotations

import datetime as dt
import inspect
import os
import re
import unittest

import checkin
import checkin_store as cs
import daily_status
import history_store
import plan_store as ps

import test_checkin_tools as checkin_cases

UTC = dt.timezone.utc
TODAY = dt.date(2026, 12, 7)
FP = "a" * 64
OTHER = "b" * 64


class Fields(unittest.TestCase):
    def test_each_field_takes_its_values_only(self):
        good = {
            "feel": (1, 3, 5),
            "legs": checkin.LEGS,
            "symptoms": checkin.SYMPTOMS,
            "pain": (0, 4, 10),
            "pain_location": ps.PAIN_LOCATIONS,
            "sharp": (True, False),
        }
        bad = {
            "feel": (0, 6, True, False, 2.0, "3", -1),
            "legs": ("Heavy", "HEAVY", "tired", " heavy", 1, True),
            "symptoms": ("cold", "None", "Nose_Throat", "fever", 0),
            "pain": (-1, 11, True, 4.5, "4"),
            "pain_location": ("Knee", "left knee", "toe", 3),
            "sharp": (1, 0, "true", "yes"),
        }
        for name, values in good.items():
            for value in values:
                with self.subTest(name=name, value=value):
                    self.assertEqual(checkin.check_field(name, value), value)
        for name, values in bad.items():
            for value in values:
                with self.subTest(name=name, value=value):
                    with self.assertRaises(checkin.CheckinError) as cm:
                        checkin.check_field(name, value)
                    self.assertNotIn(repr(value), str(cm.exception).replace(name, ""))
        self.assertIsNone(checkin.check_field("feel", None))

    def test_given_fields_leaves_out_what_was_not_given(self):
        self.assertEqual(checkin.given_fields(feel=None, legs="", symptoms="", pain=None), {})
        self.assertEqual(checkin.given_fields(feel=2, legs="", pain=0), {"feel": 2, "pain": 0})
        with self.assertRaises(checkin.CheckinError):
            checkin.given_fields(mood=3)
        with self.assertRaises(checkin.CheckinError):
            checkin.given_fields(feel=True)

    def test_symptom_and_legs_words_name_groups_not_conditions(self):
        self.assertEqual(checkin.SYMPTOMS, ("none", "nose_throat", "chest_fever_aches"))
        self.assertEqual(checkin.LEGS, ("fresh", "normal", "heavy", "sore"))
        self.assertIs(checkin.PAIN_LOCATIONS, ps.PAIN_LOCATIONS)


class Merge(unittest.TestCase):
    def test_a_first_record_keeps_what_was_not_given_null(self):
        new = checkin.merge(None, {"feel": 3})
        self.assertEqual(
            new, {"feel": 3, "legs": None, "symptoms": None, "pain": None, "pain_location": None, "sharp": None}
        )

    def test_a_correction_changes_only_the_fields_given(self):
        old = checkin.merge(None, {"feel": 2, "legs": "heavy", "symptoms": "nose_throat", "pain": 0})
        new = checkin.merge(old, {"legs": "sore"})
        self.assertEqual(new, {**old, "legs": "sore"})
        self.assertEqual(checkin.diff(old, new), (["legs"], ["feel", "symptoms", "pain", "pain_location", "sharp"], []))

    def test_a_repeat_changes_nothing(self):
        old = checkin.merge(None, {"feel": 4, "legs": "fresh"})
        new = checkin.merge(old, {"feel": 4})
        self.assertEqual(new, old)
        self.assertEqual(checkin.diff(old, new), ([], ["feel", "legs"], ["symptoms", "pain", "pain_location", "sharp"]))

    def test_nothing_given_is_refused(self):
        with self.assertRaises(checkin.CheckinError) as cm:
            checkin.merge(None, {})
        self.assertEqual(str(cm.exception), checkin.ERR_NO_FIELD)

    def test_pain_zero_sets_location_none_and_not_sharp(self):
        new = checkin.merge(None, {"pain": 0})
        self.assertEqual((new["pain_location"], new["sharp"]), ("none", False))
        sore = checkin.merge(None, {"pain": 5, "pain_location": "knee", "sharp": True})
        self.assertEqual(checkin.merge(sore, {"pain": 0})["pain_location"], "none")
        self.assertFalse(checkin.merge(sore, {"pain": 0})["sharp"])
        for given in ({"pain": 0, "pain_location": "knee"}, {"pain": 0, "sharp": True}):
            with self.subTest(given=given):
                with self.assertRaises(checkin.CheckinError) as cm:
                    checkin.merge(None, given)
                self.assertEqual(str(cm.exception), checkin.ERR_PAIN0)
        self.assertEqual(checkin.merge(None, {"pain": 0, "pain_location": "none", "sharp": False})["pain"], 0)

    def test_pain_above_zero_needs_location_and_sharp(self):
        for given in ({"pain": 5}, {"pain": 5, "pain_location": "knee"}, {"pain": 5, "sharp": False}):
            with self.subTest(given=given):
                with self.assertRaises(checkin.CheckinError) as cm:
                    checkin.merge(None, given)
                self.assertEqual(str(cm.exception), checkin.ERR_PAIN_PARTS)
        with self.assertRaises(checkin.CheckinError):
            checkin.merge(None, {"pain": 5, "pain_location": "none", "sharp": False})

    def test_a_new_pain_never_takes_the_old_not_sharp(self):
        # pain 0 stored sharp false; a new pain must give sharp again, never inherit the derived false.
        old = checkin.merge(None, {"pain": 0})
        with self.assertRaises(checkin.CheckinError):
            checkin.merge(old, {"pain": 6, "pain_location": "calf"})
        new = checkin.merge(old, {"pain": 6, "pain_location": "calf", "sharp": True})
        self.assertEqual((new["pain"], new["pain_location"], new["sharp"]), (6, "calf", True))
        # a pain changing from 6 to 3 keeps its stored location and sharpness
        self.assertEqual(checkin.merge(new, {"pain": 3})["pain_location"], "calf")
        self.assertTrue(checkin.merge(new, {"pain": 3})["sharp"])

    def test_location_or_sharp_without_pain_is_refused(self):
        for given in ({"pain_location": "knee"}, {"sharp": True}, {"feel": 3, "sharp": False}):
            with self.subTest(given=given):
                with self.assertRaises(checkin.CheckinError) as cm:
                    checkin.merge(None, given)
                self.assertEqual(str(cm.exception), checkin.ERR_NEEDS_PAIN)
        old = checkin.merge(None, {"pain": 0})
        with self.assertRaises(checkin.CheckinError):
            checkin.merge(old, {"pain_location": "knee"})
        sore = checkin.merge(None, {"pain": 5, "pain_location": "knee", "sharp": False})
        self.assertEqual(checkin.merge(sore, {"pain_location": "shin"})["pain_location"], "shin")

    def test_a_correction_never_nulls_a_field(self):
        old = checkin.merge(None, {"feel": 2, "legs": "heavy"})
        for given in ({"symptoms": "none"}, {"feel": 3}, {"pain": 0}):
            with self.subTest(given=given):
                new = checkin.merge(old, given)
                for name in ("feel", "legs"):
                    self.assertIsNotNone(new[name])


class Caps(unittest.TestCase):
    def caps(self, **given):
        return checkin.record_caps(checkin.merge(None, given))

    def test_each_record_sets_its_caps(self):
        self.assertEqual(checkin.record_caps(None), [])
        self.assertEqual(self.caps(feel=4, legs="sore", symptoms="none", pain=3, pain_location="knee", sharp=False), [])
        self.assertEqual(self.caps(symptoms="chest_fever_aches"), ["rest"])
        self.assertEqual(self.caps(symptoms="nose_throat"), ["no_hard"])
        self.assertEqual(self.caps(pain=4, pain_location="knee", sharp=False), ["no_hard"])
        self.assertEqual(self.caps(pain=1, pain_location="knee", sharp=True), ["no_hard"])
        self.assertEqual(self.caps(feel=1), ["shorten"])
        self.assertEqual(self.caps(feel=2), ["shorten"])
        self.assertEqual(self.caps(feel=3), [])
        self.assertEqual(
            self.caps(feel=2, symptoms="chest_fever_aches", pain=7, pain_location="hip", sharp=True),
            ["rest", "no_hard", "shorten"],
        )

    def test_legs_cap_nothing(self):
        for legs in checkin.LEGS:
            self.assertEqual(self.caps(legs=legs), [])


class ReadBack(unittest.TestCase):
    def test_the_design_example(self):
        record = checkin.merge(None, {"feel": 2, "legs": "heavy", "symptoms": "nose_throat", "pain": 0})
        self.assertEqual(
            checkin.read_back_en(TODAY, record),
            "Stored for 2026-12-07: feel 2 of 5, legs heavy, nose and throat only, no pain.",
        )

    def test_pain_and_not_answered(self):
        record = checkin.merge(None, {"pain": 5, "pain_location": "lower_back", "sharp": True})
        self.assertEqual(
            checkin.read_back_en(TODAY, record),
            "Stored for 2026-12-07: pain 5 of 10 at the lower back, sharp; not answered: feel, legs, symptoms.",
        )
        record = checkin.merge(None, {"symptoms": "chest_fever_aches"})
        self.assertIn("chest, fever or aches", checkin.read_back_en(TODAY, record))
        record = checkin.merge(None, {"symptoms": "none", "pain": 2, "pain_location": "knee", "sharp": False})
        self.assertIn("no cold symptoms, pain 2 of 10 at the knee, not sharp", checkin.read_back_en(TODAY, record))

    def test_record_out(self):
        record = checkin.merge(None, {"feel": 5})
        self.assertEqual(list(checkin.record_out(TODAY, record)), ["date", *checkin.FIELDS])
        self.assertEqual(checkin.record_out(TODAY, record)["date"], "2026-12-07")


class Dates(unittest.TestCase):
    def test_today_or_yesterday_only(self):
        self.assertEqual(checkin.checkin_day("", TODAY), TODAY)
        self.assertEqual(checkin.checkin_day(None, TODAY), TODAY)
        self.assertEqual(checkin.checkin_day(" 2026-12-07 ", TODAY), TODAY)
        self.assertEqual(checkin.checkin_day("2026-12-06", TODAY), dt.date(2026, 12, 6))
        for value, text in (
            ("2026-12-05", checkin.ERR_DATE_RANGE),
            ("2026-12-08", checkin.ERR_DATE_RANGE),
            ("2026-13-01", checkin.ERR_DATE_FORMAT),
            ("07/12/2026", checkin.ERR_DATE_FORMAT),
            ("yesterday", checkin.ERR_DATE_FORMAT),
            (20261207, checkin.ERR_DATE_FORMAT),
        ):
            with self.subTest(value=value):
                with self.assertRaises(checkin.CheckinError) as cm:
                    checkin.checkin_day(value, TODAY)
                self.assertEqual(str(cm.exception), text)

    def test_cutoff_is_ninety_days(self):
        now = dt.datetime(2026, 12, 7, 6, 0, tzinfo=UTC)
        self.assertEqual(checkin.CHECKIN_DAYS, 90)
        self.assertEqual(checkin.cutoff(now), dt.date(2026, 9, 8))


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


class MemoryStore(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(dt.datetime(2026, 12, 7, 6, 0, tzinfo=UTC))
        self.store = cs.MemoryCheckinStore(self.clock)

    def test_save_merges_and_answers_old_and_new(self):
        old, new = self.store.save(FP, TODAY, {"feel": 3})
        self.assertIsNone(old)
        self.assertEqual(new["feel"], 3)
        old, new = self.store.save(FP, TODAY, {"legs": "heavy"})
        self.assertEqual((old["feel"], new["feel"], new["legs"]), (3, 3, "heavy"))
        (row,) = self.store.checkins(FP, TODAY, TODAY)
        self.assertEqual((row["day"], row["feel"], row["legs"]), (TODAY, 3, "heavy"))
        with self.assertRaises(checkin.CheckinError):
            self.store.save(FP, TODAY, {"pain": 4})
        self.assertIsNone(self.store.checkins(FP, TODAY, TODAY)[0]["pain"])  # a refused merge stores nothing

    def test_values_are_checked_before_anything_is_stored(self):
        for args in ((FP, TODAY, {"feel": 9}), ("x", TODAY, {"feel": 3}), (FP, "2026-12-07", {"feel": 3})):
            with self.subTest(args=args[:2]):
                with self.assertRaises(ValueError):
                    self.store.save(*args)
        self.assertEqual(self.store.rows, {})

    def test_ninety_days_on_write_read_and_retention(self):
        old_day = dt.date(2026, 9, 1)
        self.clock.now = dt.datetime(2026, 9, 1, 6, 0, tzinfo=UTC)
        self.store.save(FP, old_day, {"feel": 1})
        self.store.save(OTHER, old_day, {"feel": 1})
        self.clock.now = dt.datetime(2026, 12, 7, 6, 0, tzinfo=UTC)
        # read: never returned, and the account's old records go in the same step
        self.assertEqual(self.store.checkins(FP, old_day, TODAY), [])
        self.assertNotIn((FP, old_day), self.store.rows)
        self.assertIn((OTHER, old_day), self.store.rows)  # another account's: its own reads, the start, the sweep
        # write: the account's old records go in the same step
        self.clock.now = dt.datetime(2026, 9, 1, 6, 0, tzinfo=UTC)
        self.store.save(FP, old_day, {"feel": 1})
        self.clock.now = dt.datetime(2026, 12, 7, 6, 0, tzinfo=UTC)
        self.store.save(FP, TODAY, {"feel": 4})
        self.assertNotIn((FP, old_day), self.store.rows)
        self.assertIn((OTHER, old_day), self.store.rows)
        self.assertEqual(self.store.retention(only_if_present=True), 1)
        self.assertEqual(self.store.retention(), 0)
        self.assertEqual(len(self.store.checkins(FP, old_day, TODAY)), 1)

    def test_the_last_kept_day_is_still_read(self):
        keep = checkin.cutoff(self.clock.now)
        self.clock.now = dt.datetime.combine(keep, dt.time(6), UTC)
        self.store.save(FP, keep, {"feel": 2})
        self.clock.now = dt.datetime(2026, 12, 7, 6, 0, tzinfo=UTC)
        self.assertEqual([r["day"] for r in self.store.checkins(FP, keep, TODAY)], [keep])

    def test_newest_first_clear_and_clear_all(self):
        for n in range(3):
            self.store.save(FP, TODAY - dt.timedelta(days=n), {"feel": 3})
        self.store.save(OTHER, TODAY, {"feel": 5})
        self.assertEqual(
            [r["day"] for r in self.store.checkins(FP, TODAY - dt.timedelta(days=5), TODAY)],
            [
                TODAY,
                TODAY - dt.timedelta(days=1),
                TODAY - dt.timedelta(days=2),
            ],
        )
        self.assertTrue(self.store.clear(FP, TODAY))
        self.assertFalse(self.store.clear(FP, TODAY))
        self.assertEqual(self.store.clear_all(FP), 2)
        self.assertEqual(self.store.clear_all(FP), 0)
        self.assertEqual(len(self.store.checkins(OTHER, TODAY, TODAY)), 1)

    def test_account_fingerprint_shares_the_history_salt(self):
        fp = self.store.account_fp("12345")
        self.assertRegex(fp, r"^[0-9a-f]{64}$")
        self.assertEqual(fp, ps.fingerprint(self.store.meta[cs.META_SALT], "12345"))
        self.assertEqual(fp, history_store.fingerprint(self.store.meta[cs.META_SALT], "12345"))
        self.assertEqual(self.store.account_fp(12345), fp)
        self.assertNotEqual(self.store.account_fp("54321"), fp)
        for bad in (None, True, "", " "):
            with self.assertRaises(ValueError):
                self.store.account_fp(bad)

    def test_another_account_flagged_refuses_every_read_and_write(self):
        self.store.save(FP, TODAY, {"feel": 3})
        self.assertEqual(self.store.recorded_account(), (None, False))
        self.store.meta[cs.META_ACCOUNT] = FP
        self.assertEqual(self.store.recorded_account(), (FP, False))
        self.store.save(FP, TODAY, {"feel": 4})  # the recorded account itself is fine
        self.store.meta[cs.META_ACCOUNT] = OTHER
        for call in (
            lambda: self.store.save(FP, TODAY, {"feel": 2}),
            lambda: self.store.checkins(FP, TODAY, TODAY),
            lambda: self.store.clear(FP, TODAY),
            lambda: self.store.clear_all(FP),
        ):
            with self.assertRaises(cs.AccountRefused):
                call()
        self.store.meta[cs.META_ACCOUNT] = FP
        self.store.meta[cs.META_MISMATCH] = "yes"
        self.assertEqual(self.store.recorded_account(), (None, True))
        with self.assertRaises(cs.AccountRefused):
            self.store.checkins(FP, TODAY, TODAY)
        self.assertEqual(self.store.rows[(FP, TODAY)]["feel"], 4)

    def test_for_history_store(self):
        class Attached:
            checkin_store = self.store

        self.assertIs(cs.for_history_store(Attached()), self.store)
        self.assertIsNone(cs.for_history_store(object()))


class MigrationFile(unittest.TestCase):
    """006 runs on its own (CHECKIN=on without history search) and as history_store's version 6."""

    def read(self, name):
        with open(os.path.join(os.path.dirname(cs.SQL_FILE), name), encoding="utf-8") as fh:
            return fh.read()

    def statements(self, text):
        body = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("--"))
        return [s.strip() for s in body.split(";") if s.strip()]

    def test_history_store_runs_it_as_version_6(self):
        files = {v: n for v, n, _p in history_store.migration_files()}
        self.assertEqual(files[6], "006_checkins.sql")
        self.assertEqual(cs.SQL_FILE, dict((n, p) for _v, n, p in history_store.migration_files())["006_checkins.sql"])

    def test_every_statement_is_idempotent(self):
        for statement in self.statements(self.read("006_checkins.sql")):
            with self.subTest(statement=statement[:40]):
                self.assertRegex(statement, r"^CREATE (SCHEMA|TABLE) IF NOT EXISTS history(\.[a-z_]+)?\b")

    def test_its_meta_table_is_001s_word_for_word(self):
        def meta(text):
            (found,) = [s for s in self.statements(text) if s.startswith("CREATE TABLE IF NOT EXISTS history.meta")]
            return re.sub(r"\s+", " ", found)

        self.assertEqual(meta(self.read("006_checkins.sql")), meta(self.read("001_history_store.sql")))

    def test_columns_match_the_fields(self):
        text = self.read("006_checkins.sql")
        table = text[text.index("CREATE TABLE IF NOT EXISTS history.checkins") :]
        columns = re.findall(r"(?m)^    ([a-z_]+) ", table)
        self.assertEqual(columns, ["account_fp", "day", *checkin.FIELDS, "created_at", "updated_at"])
        self.assertIn("PRIMARY KEY (account_fp, day)", table)
        self.assertNotRegex(table, r"\bCHECK\b")

    def test_the_lock_is_history_stores(self):
        self.assertEqual(cs.MIGRATE_LOCK_ID, history_store.MIGRATE_LOCK_ID)
        self.assertEqual(
            (cs.META_SALT, cs.META_ACCOUNT, cs.META_MISMATCH),
            (
                history_store.META_SALT,
                history_store.META_ACCOUNT,
                history_store.META_MISMATCH,
            ),
        )


class CheckinFor(unittest.TestCase):
    def setUp(self):
        self.addCleanup(checkin.configure, None)

    def test_off_answers_none(self):
        checkin.configure(None)
        self.assertFalse(checkin.enabled())
        self.assertIsNone(checkin.checkin_for(None, TODAY))
        self.assertIsNone(checkin.checkin_for("123", TODAY))

    def test_on_calls_the_reader(self):
        seen = []

        def reader(account_hint, day):
            seen.append((account_hint, day))
            return {"date": day.isoformat(), "feel": 2}

        checkin.configure(reader)
        self.assertTrue(checkin.enabled())
        self.assertEqual(checkin.checkin_for("123", TODAY), {"date": "2026-12-07", "feel": 2})
        self.assertEqual(checkin.checkin_for(None, TODAY), {"date": "2026-12-07", "feel": 2})
        self.assertEqual(seen, [("123", TODAY), (None, TODAY)])

    def test_the_span_read_weekly_status_calls(self):
        """1.3.2: checkins_between is None with the switch off or without a span reader, else the reader's."""
        start = TODAY - dt.timedelta(days=6)
        self.assertIsNone(checkin.checkins_between("123", start, TODAY))
        checkin.configure(lambda hint, day: None)
        self.assertTrue(checkin.enabled())
        self.assertIsNone(checkin.checkins_between("123", start, TODAY))
        seen = []

        def span(hint, first, last):
            seen.append((hint, first, last))
            return [{"date": first.isoformat(), "feel": 3}]

        checkin.configure(lambda hint, day: None, span)
        self.assertEqual(checkin.checkins_between("123", start, TODAY), [{"date": start.isoformat(), "feel": 3}])
        self.assertEqual(seen, [("123", start, TODAY)])
        checkin.configure(None)
        self.assertIsNone(checkin.checkins_between("123", start, TODAY))
        self.assertEqual(list(inspect.signature(checkin.checkins_between).parameters), ["account_hint", "start", "end"])

    def test_the_signature_daily_status_calls(self):
        params = list(inspect.signature(checkin.checkin_for).parameters)
        self.assertEqual(params, ["account_hint", "day"])
        self.assertEqual(list(inspect.signature(checkin.enabled).parameters), [])

    def test_the_cap_names_are_daily_status_caps(self):
        import daily_status

        self.assertEqual(checkin.CAPS, daily_status.CAP_KINDS)
        self.assertEqual(frozenset(checkin.SYMPTOMS), daily_status.CHECKIN_SYMPTOMS)
        self.assertEqual(frozenset(checkin.LEGS), daily_status.CHECKIN_LEGS)
        self.assertEqual(checkin.FIELDS, daily_status.CHECKIN_KEYS)
        self.assertEqual(checkin.PAIN_CAP, daily_status.PAIN_CAP_THRESHOLD)

    def test_the_words_daily_status_expects(self):
        self.assertEqual(checkin.SYMPTOMS, ("none", "nose_throat", "chest_fever_aches"))
        self.assertEqual(checkin.LEGS, ("fresh", "normal", "heavy", "sore"))
        self.assertEqual(checkin.FIELDS, ("feel", "legs", "symptoms", "pain", "pain_location", "sharp"))


def rec(day, **kw):
    """A check-in in record_out()'s form: every field null but the ones given."""
    out = {"date": day.isoformat() if isinstance(day, dt.date) else day}
    out.update(dict.fromkeys(checkin.FIELDS))
    out.update(kw)
    return out


def ago(n):
    return TODAY - dt.timedelta(days=n)


class CarryOver(unittest.TestCase):
    """Daily rules v6 (1.4.2, shadow only): a check-in's cap holds on the days after it until a later check-in
    answers that field again or CARRY_DAYS pass."""

    def caps(self, earlier, today=None):
        return [(c["cap"], c["source"], c["days"]) for c in checkin.carried_caps(TODAY, today, earlier)]

    def test_seven_days_from_the_ioc_review(self):
        self.assertEqual(checkin.CARRY_DAYS, 7)

    def test_each_symptom_group_and_pain_is_carried(self):
        self.assertEqual(self.caps([rec(ago(1), symptoms="chest_fever_aches")]), [("rest", "carried_symptoms", 1)])
        self.assertEqual(self.caps([rec(ago(2), symptoms="nose_throat")]), [("no_hard", "carried_symptoms", 2)])
        pain = rec(ago(1), pain=4, pain_location="knee", sharp=False)
        self.assertEqual(self.caps([pain]), [("no_hard", "carried_pain", 1)])
        sharp = rec(ago(3), pain=2, pain_location="knee", sharp=True)
        self.assertEqual(self.caps([sharp]), [("no_hard", "carried_pain", 3)])
        both = [rec(ago(1), symptoms="chest_fever_aches", pain=6, pain_location="calf", sharp=False)]
        self.assertEqual(self.caps(both), [("rest", "carried_symptoms", 1), ("no_hard", "carried_pain", 1)])
        item = checkin.carried_caps(TODAY, None, [rec(ago(2), symptoms="nose_throat")])[0]
        self.assertEqual(item, {"cap": "no_hard", "source": "carried_symptoms", "from": ago(2).isoformat(), "days": 2})

    def test_nothing_under_the_cap_is_carried(self):
        for row in (
            rec(ago(1), symptoms="none"),
            rec(ago(1), pain=3, pain_location="knee", sharp=False),
            rec(ago(1), pain=0, pain_location="none", sharp=False),
            rec(ago(1), feel=1, legs="sore"),  # feel and legs are never carried
        ):
            with self.subTest(row=row):
                self.assertEqual(self.caps([row]), [])

    def test_it_expires_after_seven_days(self):
        self.assertEqual(self.caps([rec(ago(7), symptoms="chest_fever_aches")]), [("rest", "carried_symptoms", 7)])
        self.assertEqual(self.caps([rec(ago(8), symptoms="chest_fever_aches")]), [])
        self.assertEqual(self.caps([rec(TODAY, symptoms="chest_fever_aches")]), [])  # today's is v5's own

    def test_a_later_answer_ends_or_changes_it(self):
        chest = rec(ago(4), symptoms="chest_fever_aches")
        self.assertEqual(self.caps([chest, rec(ago(2), symptoms="none")]), [])
        self.assertEqual(self.caps([chest, rec(ago(2), symptoms="nose_throat")]), [("no_hard", "carried_symptoms", 2)])
        # a check-in that did not answer the field is "not asked", never "gone"
        self.assertEqual(self.caps([chest, rec(ago(2), feel=4)]), [("rest", "carried_symptoms", 4)])
        pain = rec(ago(3), pain=7, pain_location="knee", sharp=True)
        self.assertEqual(self.caps([pain, rec(ago(1), pain=2, pain_location="knee", sharp=False)]), [])
        self.assertEqual(self.caps([pain, rec(ago(1), symptoms="none")]), [("no_hard", "carried_pain", 3)])
        # order of the rows does not matter
        self.assertEqual(self.caps([rec(ago(2), symptoms="none"), chest]), [])

    def test_todays_check_in_decides_its_own_fields(self):
        chest = [rec(ago(1), symptoms="chest_fever_aches", pain=5, pain_location="knee", sharp=False)]
        self.assertEqual(self.caps(chest, today=rec(TODAY, symptoms="none")), [("no_hard", "carried_pain", 1)])
        self.assertEqual(
            self.caps(chest, today=rec(TODAY, pain=0, pain_location="none", sharp=False)),
            [("rest", "carried_symptoms", 1)],
        )
        self.assertEqual(
            self.caps(chest, today=rec(TODAY, feel=3)),
            [("rest", "carried_symptoms", 1), ("no_hard", "carried_pain", 1)],
        )

    def test_bad_rows_are_skipped(self):
        rows = [None, "x", {"date": "not a date", "symptoms": "chest_fever_aches"}, {"symptoms": "chest_fever_aches"}]
        self.assertEqual(self.caps(rows), [])
        self.assertEqual(self.caps(None), [])
        self.assertEqual(
            self.caps([rec(ago(1), symptoms="chest_fever_aches")], today={}), [("rest", "carried_symptoms", 1)]
        )


class RulesV6Setting(unittest.TestCase):
    def setUp(self):
        checkin._WARNED.clear()
        self.addCleanup(checkin._WARNED.clear)

    def test_shadow_by_default_and_off(self):
        self.assertEqual(checkin.rules_v6_mode({}), "shadow")
        self.assertEqual(checkin.rules_v6_mode({"RULES_V6": " Shadow "}), "shadow")
        self.assertEqual(checkin.rules_v6_mode({"RULES_V6": "off"}), "off")

    def test_on_is_taken_and_another_value_is_shadow_with_one_warning(self):
        with self.assertNoLogs("garmin_ext.checkin", "WARNING"):
            self.assertEqual(checkin.rules_v6_mode({"RULES_V6": " ON "}), "on")
        with self.assertLogs("garmin_ext.checkin", "WARNING") as logs:
            self.assertEqual(checkin.rules_v6_mode({"RULES_V6": "maybe"}), "shadow")
            self.assertEqual(checkin.rules_v6_mode({"RULES_V6": "yes"}), "shadow")
        self.assertEqual(len(logs.output), 1)  # once per process
        self.assertIn(checkin.RULES_V6_WARN_BAD, logs.output[0])
        self.assertNotIn("maybe", "\n".join(logs.output))

    def test_on_says_once_per_process_that_version_6_is_applied(self):
        with self.assertLogs("garmin_ext.checkin", "INFO") as logs:
            for _ in range(3):
                self.assertEqual(checkin.rules_v6_mode({"RULES_V6": "on"}), "on")
        self.assertEqual([(r.levelname, r.getMessage()) for r in logs.records], [("INFO", checkin.RULES_V6_INFO_ON)])
        self.assertIn("version 6", checkin.RULES_V6_INFO_ON)
        self.assertNotIn("rules v6", checkin.RULES_V6_INFO_ON)  # the e2e script counts the "rules v6 shadow" lines
        for value in ("", "shadow", "off"):
            with self.assertNoLogs("garmin_ext.checkin", "INFO"):
                checkin.rules_v6_mode({"RULES_V6": value})


class RedFlagNote(checkin_cases.Case):
    """log_checkin's answer asks for the referral sentence again when the call reports a red flag (1.4.4) or one is
    stored for the date (1.4.5), with no cap note beside it. caps is what it was."""

    def check_note(self, out, text):
        self.assertIn(text, out["note"])
        self.assertIn('word for word: "' + daily_status.RED_FLAG_REFERRAL_EN + '"', out["note"])
        for milder in checkin_cases.ct.CAP_NOTES.values():
            self.assertNotIn(milder, out["note"])

    def test_sharp_pain_reported_now(self):
        out = self.log(feel=2, pain=5, pain_location="calf", sharp=True)
        self.assertEqual(out["caps"], ["no_hard", "shorten"])
        self.check_note(out, daily_status.RED_FLAG_STORED)
        out = self.log(feel=3)  # kept, not reported again: the stored record decides (1.4.5)
        self.assertIs(out["checkin"]["sharp"], True)
        self.check_note(out, daily_status.RED_FLAG_HELD["pain",])
        out = self.log(pain=0)  # and the date holds after "no pain"
        self.assertEqual((out["checkin"]["sharp"], out["caps"]), (False, []))
        self.check_note(out, daily_status.RED_FLAG_HELD["pain",])

    def test_chest_fever_or_aches_reported_now(self):
        out = self.log(feel=1, symptoms="chest_fever_aches")
        self.assertEqual(out["caps"], ["rest", "shorten"])
        self.check_note(out, daily_status.RED_FLAG_STORED_SYMPTOMS)
        out = self.log(legs="heavy")  # kept, not reported again: the stored record decides (1.4.5)
        self.check_note(out, daily_status.RED_FLAG_STORED_SYMPTOMS)
        for milder, caps in (("nose_throat", ["no_hard", "shorten"]), ("none", ["shorten"])):
            out = self.log(symptoms=milder)  # corrected: caps follow the record, the sentence holds that date
            self.assertEqual(out["caps"], caps)
            self.check_note(out, daily_status.RED_FLAG_HELD["symptoms",])
            self.assertNotIn("harp pain", out["note"])

    def test_both_say_the_sentence_once(self):
        out = self.log(symptoms="chest_fever_aches", pain=5, pain_location="calf", sharp=True)
        self.assertEqual(out["caps"], ["rest", "no_hard"])
        self.check_note(out, daily_status.RED_FLAG_HELD["pain", "symptoms"])
        self.assertEqual(out["note"].count(daily_status.RED_FLAG_REFERRAL_EN), 1)

    def test_no_red_flag_keeps_the_cap_notes(self):
        for fields in ({"pain": 5, "pain_location": "calf", "sharp": False}, {"symptoms": "nose_throat"}):
            with self.subTest(fields=fields):
                out = self.log(**fields)
                self.assertNotIn("red flag", out["note"])
                self.assertIn("no hard session", out["note"])


if __name__ == "__main__":
    unittest.main()
