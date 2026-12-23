"""Daily rules v6 applied (RULES_V6=on, daily_status/v6.py, 1.4.5): a carried cap, the race day, and that the default
answers stay v5's.

    cd ext && python3 -m unittest discover -s tests -t tests -p test_daily_status_v6.py

Standard library only (the property test needs Hypothesis).
"""

from __future__ import annotations

import copy
import datetime as dt
import logging
import unittest
from unittest import mock

import test_daily_status_shadow as shadow
from test_daily_status_notes import assert_doctors_day, race, tracking
from test_daily_status_support import (
    DAY,
    NEXT,
    build,
    checkin,
    fake_tracking,
    hard_today,
    plan_client,
    setUpModule as setUpModule,
    tearDownModule as tearDownModule,
)
from test_hyp_support import given, HAVE_HYPOTHESIS, HealthCheck, NEEDS_HYPOTHESIS, settings, st

import checkin as real_checkin
import daily_status as ds
import status_common as sc

day_ago, shadow_checkin = shadow.day_ago, shadow.shadow_checkin
RANK = {
    "no_planned_workout": -1,
    "done_today": -1,
    "race_day": 0,
    "as_planned": 0,
    "no_recovery_data": 0,
    "as_planned_may_stop": 1,
    "shorten": 2,
    "zone2_or_shorten": 2,
    "short_zone2_or_rest": 3,
    "rest": 4,
}


def fresh_hard():
    """hard_today() with the last workout absorbed: green, a hard session, as_planned."""
    client = hard_today()
    for row in client.data[f"readiness:{DAY}"]:
        row["recoveryTime"] = 60
    return client


class Case(unittest.TestCase):
    def setUp(self):
        self._log = (ds.log.handlers[:], ds.log.propagate)
        ds.log.handlers, ds.log.propagate = [logging.NullHandler()], False
        self.addCleanup(lambda: setattr(ds.log, "handlers", self._log[0]) or setattr(ds.log, "propagate", self._log[1]))

    def status(self, record=None, earlier=(), mode="on", plans=None, client=None, morning=None, **kw):
        modules = {
            "checkin": morning or shadow_checkin(record, earlier, mode=mode),
            "plan_tracking": plans or fake_tracking(store=None),
        }
        with mock.patch.dict("sys.modules", modules):
            return build(client or plan_client(), **kw)


class CarriedCaps(Case):
    def test_symptoms_two_days_ago_are_rest_today(self):
        with self.assertNoLogs(ds.log, "INFO"):  # it decides, so there is no shadow line
            out = self.status(None, shadow.CHEST_2D, client=hard_today())
        self.assertEqual((out["rules_version"], out["recommendation"]), (6, "rest"))
        self.assertEqual(out["recommendation_en"], ds.RECOMMENDATION_EN["rest"])
        cap = out["caps"][0]
        self.assertEqual(
            {k: cap[k] for k in ("cap", "source", "from", "days", "changed")},
            {"cap": "rest", "source": "carried_symptoms", "from": "2026-03-16", "days": 2, "changed": True},
        )
        self.assertTrue(cap["advice_en"].startswith(ds.RED_FLAG_REFERRAL_EN))
        self.assertTrue(cap["advice_en"].endswith("check in today, symptoms included, to update it."))
        self.assertNotIn("symptom_note", out)  # it says that the advice does not count the check-in: here it does

    def test_pain_and_nose_carry_no_hard(self):
        out = self.status(None, shadow.PAIN_1D, client=hard_today())
        self.assertEqual((out["recommendation"], out["caps"][0]["source"]), ("zone2_or_shorten", "carried_pain"))
        self.assertIn("pain included", out["caps"][0]["advice_en"])
        out = self.status(None, [day_ago(2, symptoms="nose_throat")], client=hard_today())
        self.assertEqual((out["recommendation"], out["caps"][0]["cap"]), ("zone2_or_shorten", "no_hard"))

    def test_todays_own_answer_or_a_correction_ends_it(self):
        for record, earlier in (
            (checkin(symptoms="none"), shadow.CHEST_2D),
            (None, shadow.CHEST_2D + [day_ago(1, symptoms="none")]),  # a later check-in, or a corrected one
            (None, [day_ago(8, symptoms="chest_fever_aches")]),
            (None, []),
        ):
            with self.subTest(record=record, earlier=earlier):
                out = self.status(record, earlier, client=hard_today())
                self.assertEqual(out["rules_version"], 6)
                self.assertNotIn("caps", out)
                self.assertNotIn("checkin_earlier", out["missing"])

    def test_v5s_caps_stay_and_come_first(self):
        out = self.status(checkin(pain=5, pain_location="knee", sharp=False), shadow.CHEST_2D, client=fresh_hard())
        self.assertEqual([c["source"] for c in out["caps"]], ["checkin_pain", "carried_symptoms"])
        self.assertEqual(out["recommendation"], "rest")
        self.assertEqual(out["recommendation_uncapped"], "as_planned")
        self.assertIn("pain_cap", out)

    def test_an_earlier_read_that_fails_is_missing_never_silent(self):
        with self.assertLogs(ds.log, "WARNING"):
            out = self.status(None, morning=shadow_checkin(None, shadow.CHEST_2D, mode="on", raise_span=True))
        self.assertEqual((out["rules_version"], out["missing"][-1]), (6, ds.MISSING_EARLIER))
        out = self.status(None, morning=shadow_checkin(None, None or [], mode="shadow", raise_span=False))
        self.assertNotIn(ds.MISSING_EARLIER, out["missing"])

    def test_the_text_names_the_check_in(self):
        text = self.status(None, shadow.CHEST_2D, client=hard_today(), text_format="markdown")["text"]
        self.assertIn(sc.md_escape("Carried over from the check-in of 2026-03-16: rest today"), text)

    def test_the_a8_pointer_follows_a_carried_cap(self):
        """The plan's quality session of today: the review's A8 can ease it, as for a cap of v5."""
        status = {"date": DAY, "level": "green", "recommendation": "as_planned", "today": [], "flags": []}
        carried = real_checkin.carried_caps(dt.date.fromisoformat(DAY), None, shadow.PAIN_1D)
        ds.apply_v6(status, carried, [{"class": "hard_or_long", "completed": False}], True, "20260318-run", ())
        self.assertEqual(status["plan_swap"]["workout_key"], "20260318-run")
        self.assertEqual(ds.strongest_cap(status), "no_hard")

    def test_a_red_flag_of_today_decides_over_a_carried_cap(self):
        """Rules v6 keep their number; its carried cap, milder or older, does not stand beside the doctor's check."""
        record = checkin(pain=6, pain_location="knee", sharp=True)
        for earlier in ([], shadow.CHEST_2D, shadow.PAIN_1D, [day_ago(2, symptoms="nose_throat")]):
            for races in ([], [race(0)]):
                out = self.status(record, earlier, plans=tracking(races), client=fresh_hard())
                assert_doctors_day(self, out)
                self.assertEqual((out["rules_version"], len(out["caps"])), (6, 1))
                self.assertNotIn("from", out["caps"][0])

    def test_log_feedbacks_sharp_pain_is_asked_about(self):
        """v6 carries a check-in's pain with its own advice, never log_feedback's."""
        logged = tracking([])
        logged.sharp_pain_days = lambda *a, **kw: [dt.date.fromisoformat(DAY) - dt.timedelta(days=2)]
        self.assertEqual(self.status(plans=logged)["symptom_note"], ds.PAIN_NOTE_EN.format(date="2026-03-16"))
        sharp = [day_ago(1, pain=6, pain_location="knee", sharp=True)]
        self.assertNotIn("symptom_note", self.status(None, sharp, plans=tracking([])))


class RaceDay(Case):
    def test_a_race_today_replaces_the_training_words(self):
        out = self.status(plans=tracking([race(0)]), client=hard_today())  # yellow: its caution stays
        self.assertEqual((out["level"], out["recommendation"]), ("yellow", "as_planned_may_stop"))
        out = self.status(plans=tracking([race(0)]), client=fresh_hard())
        self.assertEqual((out["recommendation"], out["recommendation_en"]), ("race_day", "Race day."))
        self.assertEqual((out["rules_version"], out["level"]), (6, "green"))
        self.assertEqual(sc.compact_json(out).count("ules judge training days, not a race"), 1)  # race_note's

    def test_the_day_before_has_the_note_only(self):
        with_race = self.status(plans=tracking([race(1)]), client=fresh_hard())
        without = self.status(plans=tracking([]), client=fresh_hard())
        self.assertEqual(with_race["recommendation"], without["recommendation"])
        self.assertEqual(with_race["race_note"]["date"], NEXT)

    def test_a_caution_is_never_taken_away(self):
        for code in ds.RECOMMENDATION_EN:
            status = {"date": DAY, "level": "green", "recommendation": code, "today": None}
            ds.apply_v6(status, [], None, False, None, [race(0)])
            want = "race_day" if code in ("as_planned", "no_planned_workout") else code
            self.assertEqual(status["recommendation"], want)

    def test_a_red_flag_on_race_day_is_rest(self):
        """In today's check-in or carried: the referral sentence first and whole, no race_day."""
        said = ds.RED_FLAG_DAY_EN["symptoms",]
        for record, earlier, start in (
            (checkin(symptoms="chest_fever_aches"), [], said),
            (None, shadow.CHEST_2D, ds.RED_FLAG_REFERRAL_EN),
        ):
            with self.subTest(record=record):
                plans = tracking([race(0)])
                out = self.status(record, earlier, plans=plans, client=fresh_hard(), text_format="markdown")
                self.assertEqual(out["recommendation"], "rest")
                first = next(line for line in out["text"].split("\n") if line.startswith("- "))
                self.assertEqual(first, "- " + sc.md_escape(start))
                self.assertIn(ds.RED_FLAG_REFERRAL_EN, out["caps"][0]["advice_en"])

    def test_it_works_with_the_check_in_off(self):
        off = shadow_checkin(None, shadow.CHEST_2D, mode="on")
        off.enabled = lambda: False
        out = self.status(morning=off, plans=tracking([race(0)]), client=fresh_hard())
        self.assertEqual((out["recommendation"], out["rules_version"]), ("race_day", 6))
        self.assertNotIn(ds.MISSING_EARLIER, out["missing"])


class DefaultIsV5(Case):
    """Unset, shadow and off: the same decisions, whatever is carried and whatever race is near."""

    def test_the_decisions_are_v5s(self):
        keys = ("rules_version", "level", "level_reason", "flags", "recommendation", "recommendation_en", "caps")
        for earlier in ([], shadow.CHEST_2D, shadow.CARRY_ALL):
            for races in ([], [race(0)], [race(1)]):
                for client in (plan_client, fresh_hard):
                    plain = self.status(checkin(feel=3), [], mode="off", plans=tracking([]), client=client())
                    for mode in ("", "shadow", "off", "bad"):
                        with self.subTest(earlier=earlier, races=races, mode=mode):
                            out = self.status(checkin(feel=3), earlier, mode, tracking(races), client())
                            self.assertEqual([out.get(k) for k in keys], [plain.get(k) for k in keys])
                            self.assertEqual(out["rules_version"], 5)


answers = st.fixed_dictionaries(
    {
        "symptoms": st.sampled_from([None, "none", "nose_throat", "chest_fever_aches"]),
        "pain": st.none() | st.integers(0, 10),
        "sharp": st.booleans(),
    }
)
rows = st.lists(st.tuples(st.integers(1, 9), answers), max_size=6)


@unittest.skipUnless(HAVE_HYPOTHESIS, NEEDS_HYPOTHESIS)
class NeverWeaker(unittest.TestCase):
    @settings(
        max_examples=400, deadline=None, derandomize=True, database=None, suppress_health_check=[HealthCheck.too_slow]
    )
    @given(
        st.sampled_from([c for c in ds.RECOMMENDATION_EN if c != "race_day"]),
        st.sampled_from(["green", "yellow", "red", "incomplete"]),
        st.none() | answers,
        rows,
        st.sampled_from([(), (0,), (1,), (0, 1)]),
        st.none()
        | st.lists(
            st.fixed_dictionaries({"class": st.sampled_from(["easy", "hard_or_long"]), "completed": st.booleans()}),
            max_size=2,
        ),
    )
    def test_v6_is_v5_or_stricter_and_the_race_never_beats_a_cap(self, code, level, record, earlier, races, today):
        """Default settings: apply_caps alone, the same input, the same answer (v5). On: never a weaker code, the level
        and the flags untouched."""
        day = dt.date.fromisoformat(DAY)
        status = {"date": DAY, "level": level, "flags": [], "recommendation": code, "rules_version": 5, "today": today}
        status["recommendation_en"] = ds.recommendation_en(code, today)
        ds.apply_caps(status, None, record, today)
        before = copy.deepcopy(status)
        spans = [dict(row, date=(day - dt.timedelta(days=n)).isoformat()) for n, row in earlier]
        carried = real_checkin.carried_caps(day, record, spans)
        shadow_line = ds.shadow_v6(status, record, spans)
        self.assertEqual(status, before)  # the default touches nothing
        ds.apply_v6(status, carried, today, False, None, [race(n) for n in races])
        self.assertEqual((status["level"], status["flags"], status["today"]), (level, [], today))
        self.assertGreaterEqual(RANK[status["recommendation"]], RANK[before["recommendation"]])
        if status["recommendation"] == "race_day":
            self.assertTrue(0 in races and not carried and "caps" not in status)
        elif shadow_line is not None:
            self.assertEqual(status["recommendation"], shadow_line["v6"])  # the shadow says what "on" does


if __name__ == "__main__":
    unittest.main()
