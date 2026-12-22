"""Tests for the fixed notes of get_daily_status (daily_status/notes.py, 1.4.5): the race-day sentence, and
that no note changes a decision.

    cd ext && python3 -m unittest discover -s tests -t tests -p test_daily_status_notes.py

Standard library only (the property test needs Hypothesis).
"""

from __future__ import annotations

import copy
import datetime as dt
import json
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


@unittest.skipUnless(HAVE_HYPOTHESIS, NEEDS_HYPOTHESIS)
class NotesDecideNothing(unittest.TestCase):
    @settings(
        max_examples=300, deadline=None, derandomize=True, database=None, suppress_health_check=[HealthCheck.too_slow]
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
