"""Property-based test (Hypothesis) for the red-flag note over sequences of log_feedback and log_checkin (1.4.5).

    cd ext && python3 -m unittest discover -s tests -t tests -p "test_properties_red_flag.py" -v

Over random calls of the three pain-taking forms (a plan session, a date, the check-in) on one or two days: from the
call that reports sharp pain or a check-in's chest_fever_aches on, every stored answer of that day, and none of the
next day's until one reports it again, carries the whole referral sentence once, names the kinds that were logged and gives none of the milder
advice; before it, no answer does. A check-in's caps are the rest cap from then on, and what its values say before. The
daily status of such a day is the doctor's check, whatever was corrected; a day without one is decided by the values. The models below are the owner's rule, not the code's. Skipped ("needs hypothesis") where hypothesis is not installed.
"""

import datetime as dt
import json
import unittest

import checkin
import daily_status as ds
import red_flag_days as rfd
import test_daily_status_notes as notes
from test_daily_status_support import setUpModule as setUpModule, tearDownModule as tearDownModule
from test_hyp_support import given, HAVE_HYPOTHESIS, HealthCheck, NEEDS_HYPOTHESIS, settings, st
import test_red_flag_days as cases

PROPS = dict(
    max_examples=300, deadline=None, derandomize=True, database=None, suppress_health_check=[HealthCheck.too_slow]
)
MILDER = ("no hard session", "easy only", "persists", "add load", "shorter session")
pain = st.one_of(
    st.just({}),
    st.just({"pain": 0}),
    st.builds(
        lambda p, where, sharp: {"pain": p, "pain_location": where, "sharp": sharp},
        st.integers(1, 10),
        st.sampled_from(["shin", "calf"]),
        st.booleans(),
    ),
    st.just({"pain_location": "knee"}),
    st.just({"sharp": True}),
    st.just({"sharp": False}),
)
call = st.tuples(
    st.sampled_from(["session", "date", "checkin"]),
    st.integers(0, 1),  # the record's date: that many days before the day of the call (a session's is fixed)
    pain,
    st.integers(1, 5) | st.none(),  # rpe or feel
    st.sampled_from([None, None, "none", "nose_throat", "chest_fever_aches"]),  # a check-in's symptoms
)
sequences = st.lists(st.tuples(st.booleans(), call), min_size=1, max_size=9)  # True: a day passes first (once)


def told_in(text, args):
    """The kinds a refused call says it holds the day for."""
    if rfd.NOT_STORED_HELD not in text:
        return []
    told = {
        "pain": args.get("sharp") is True and args.get("pain") != 0,
        "symptoms": args.get("symptoms") == "chest_fever_aches",
    }
    return [kind for kind in told if told[kind]]


@unittest.skipUnless(HAVE_HYPOTHESIS, NEEDS_HYPOTHESIS)
class Sequences(unittest.TestCase):
    @settings(**PROPS)
    @given(sequences, st.booleans())
    def test_from_sharp_pain_on_the_sentence_is_the_last_word_of_the_day(self, steps, early):
        world = cases.Tools("setUp")
        world.setUp()
        if early:  # the plan session of 1 December is tomorrow's
            world.today, world.clock.now = cases.YESTERDAY, world.clock.now - dt.timedelta(days=1)
        try:
            flagged = {"pain": set(), "symptoms": set()}  # the dates each was logged on
            moved = False
            for later, (form, back, values, effort, symptoms) in steps:
                if later and not moved:
                    moved, world.today = True, world.today + dt.timedelta(days=1)
                    world.clock.now += dt.timedelta(days=1)
                day = world.today - dt.timedelta(days=back)
                args = dict(values)
                if form == "checkin":
                    args.update({"symptoms": symptoms} if symptoms else {})
                    text = world.check.log(date=day.isoformat(), feel=effort, **args)
                else:
                    key = {"date": day.isoformat()}
                    if form == "session":
                        key = {"workout_key": "20261202-run"}  # planned for 1 December, whatever the day
                        day = cases.TODAY
                    text = world.svc.feedback(rpe=effort, **key, **args)
                if text.startswith("Error"):  # refused: nothing stored, but a red flag told in it holds (1.4.6)
                    self.assertEqual(ds.RED_FLAG_REFERRAL_EN in text, ds.red_flag_told(args) is not None)
                    for kind in told_in(text, args):
                        flagged[kind].add(world.today)
                    continue
                out = json.loads(text)
                stored = out["checkin"] if form == "checkin" else out
                if stored["sharp"] and args.get("sharp") is True:
                    flagged["pain"].add(world.today)
                if args.get("symptoms") == "chest_fever_aches":
                    flagged["symptoms"].add(world.today)
                want = [kind for kind in flagged if world.today in flagged[kind]]
                if form == "checkin":
                    self.assertEqual(out["caps"], ["rest"] if want else checkin.record_caps(stored))
                self.assertEqual(out["note"].count(ds.RED_FLAG_REFERRAL_EN), int(bool(want)), (steps, out))
                if want:
                    said = out["note"].lower()
                    self.assertEqual(["sharp pain" in said, "symptoms" in said], ["pain" in want, "symptoms" in want])
                    for words in MILDER:
                        self.assertNotIn(words, out["note"])
        finally:
            world.doCleanups()

    @settings(**dict(PROPS, max_examples=60))
    @given(
        st.lists(
            st.tuples(pain, st.sampled_from([None, "none", "nose_throat", "chest_fever_aches"])),
            min_size=1,
            max_size=5,
        )
    )
    def test_the_marks_of_a_days_check_ins_decide_the_day(self, answers):
        """The report over the check-in as it now stands: a red flag of that day decides it, corrected or not."""
        world, report = cases.Tools("setUp"), notes.Case("setUp")
        world.setUp()
        report.setUp()
        try:
            world.today, seen = dt.date.fromisoformat(notes.DAY), set()
            for values, symptoms in answers:
                args = dict(values, **({"symptoms": symptoms} if symptoms else {}))
                text = world.check.log(**args) if args else "Error"
                if not text.startswith("Error"):
                    seen |= {"pain"} if json.loads(text)["checkin"]["sharp"] else set()
                    seen |= {"symptoms"} if symptoms == "chest_fever_aches" else set()
                seen |= set(told_in(text, args))
            record = world.check.record_for(cases.PROFILE, world.today)
            held = world.check.red_flag_held(cases.PROFILE, world.today)
            self.assertEqual(set(held), seen)
            plain = report.status(morning=notes.morning(record), client=notes.hard_today())
            out = report.status(morning=notes.morning(record, held=held), client=notes.hard_today())
            if seen:
                notes.assert_doctors_day(self, out)
            else:
                self.assertEqual(notes.stable(out), notes.stable(plain))
            self.assertEqual(ds.RED_FLAG_REFERRAL_EN in json.dumps(out), bool(seen))
        finally:
            report.doCleanups()
            world.doCleanups()


if __name__ == "__main__":
    unittest.main()
