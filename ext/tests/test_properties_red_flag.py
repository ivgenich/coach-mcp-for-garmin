"""Property-based test (Hypothesis) for the red-flag note over sequences of log_feedback and log_checkin (1.4.5).

    cd ext && python3 -m unittest discover -s tests -t tests -p "test_properties_red_flag.py" -v

Over random calls of the three pain-taking forms (a plan session, a date, the check-in) on one or two days: from the
call that reports sharp pain on, every stored answer of that day, and every answer for that date, carries the whole
referral sentence once and none of the milder advice; before it, no answer does. The model below is the owner's rule,
not the code's. Skipped ("needs hypothesis") where hypothesis is not installed.
"""

import datetime as dt
import json
import unittest

import daily_status as ds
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
    st.integers(0, 1),  # the record's date: that many days before the day of the call
    pain,
    st.integers(1, 5) | st.none(),  # rpe or feel
)
sequences = st.lists(st.tuples(st.booleans(), call), min_size=1, max_size=9)  # True: a day passes first (once)


@unittest.skipUnless(HAVE_HYPOTHESIS, NEEDS_HYPOTHESIS)
class Sequences(unittest.TestCase):
    @settings(**PROPS)
    @given(sequences)
    def test_from_sharp_pain_on_the_sentence_is_the_last_word_of_the_day(self, steps):
        world = cases.Tools("setUp")
        world.setUp()
        try:
            flagged = set()  # the dates sharp pain was logged for or on
            moved = False
            for later, (form, back, values, effort) in steps:
                if later and not moved:
                    moved, world.today = True, world.today + dt.timedelta(days=1)
                day = world.today - dt.timedelta(days=back)
                args = dict(values)
                if form == "checkin":
                    text = world.check.log(date=day.isoformat(), feel=effort, **args)
                else:
                    key = {"date": day.isoformat()}
                    if form == "session":
                        key = {"workout_key": "20261202-run"}  # planned for 1 December, whatever the day
                        day = cases.TODAY
                    text = world.svc.feedback(rpe=effort, **key, **args)
                if text.startswith("Error"):
                    continue  # refused: nothing stored, nothing said
                out = json.loads(text)
                stored = out["checkin"] if form == "checkin" else out
                if stored["sharp"] and args.get("sharp") is True:
                    flagged |= {day, world.today}
                want = int(bool({day, world.today} & flagged))
                self.assertEqual(out["note"].count(ds.RED_FLAG_REFERRAL_EN), want, (steps, out))
                if want:
                    for words in MILDER:
                        self.assertNotIn(words, out["note"])
        finally:
            world.doCleanups()


if __name__ == "__main__":
    unittest.main()
