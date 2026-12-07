"""Property-based tests (Hypothesis) for daily status rules v5: the cap stage and level_reason.

    cd ext && python3 -m unittest discover -s tests -t tests -p "test_properties_daily_caps.py" -v

Over random flags, recovery, today's planned workouts (None: key mode, empty, mixes), logged pain and stored
check-ins (valid and invalid values): a cap never makes the advice less strict, never touches the flags or
the level, does nothing without a check-in or pain, is monotone in how bad the check-in is, and is idempotent;
level_and_reason agrees with level_of. Skipped ("needs hypothesis") where hypothesis is not installed. Runs
are derandomized and keep no example database, so CI sees the same examples every time.
"""

import copy
import unittest

import daily_status as ds

from test_hyp_support import given, HAVE_HYPOTHESIS, HealthCheck, NEEDS_HYPOTHESIS, settings, st

PROPS = dict(
    max_examples=300, deadline=None, derandomize=True, database=None, suppress_health_check=[HealthCheck.too_slow]
)

# The strictness order (docs/daily-status.md, "Daily status rules v5"); no_planned_workout and done_today have
# no rank of their own and sit below every other code, since only a cap moves them.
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
SYMPTOM_ORDER = (None, "none", "nose_throat", "chest_fever_aches")  # worse to the right (None: not answered)
DAY = "2026-03-18"

flag_ids = st.lists(st.sampled_from(list(ds.FLAG_LEVELS)), unique=True, max_size=6)
recoveries = st.fixed_dictionaries(
    {
        "sleep_hours": st.none() | st.floats(min_value=3, max_value=10),
        "readiness": st.none() | st.integers(min_value=1, max_value=100),
    }
)
workout = st.fixed_dictionaries({"class": st.sampled_from(["easy", "hard_or_long"]), "completed": st.booleans()})
todays = st.none() | st.lists(workout, max_size=3)
pains = st.none() | st.fixed_dictionaries(
    {
        "source": st.sampled_from([ds.PAIN_FROM_PLAN, ds.PAIN_BY_DATE]),
        "workout_key": st.none() | st.just("20260317-run"),
        "date": st.sampled_from(["2026-03-17", DAY]),
        "role": st.none() | st.just("long"),
        "sport": st.none() | st.just("run"),
        "pain": st.integers(min_value=0, max_value=10),
        "pain_location": st.sampled_from(["knee", "calf", "none"]),
        "sharp": st.booleans(),
        "hard_left": st.booleans(),
    }
).filter(lambda p: p["pain"] >= ds.PAIN_CAP_THRESHOLD or p["sharp"])  # the readers return only these
# Stored values, the invalid ones too (checkin_out reads those as not answered).
checkins = st.none() | st.fixed_dictionaries(
    {
        "feel": st.none() | st.integers(min_value=0, max_value=6) | st.just(True),
        "legs": st.none() | st.sampled_from(["fresh", "normal", "heavy", "sore", "SORE"]),
        "symptoms": st.sampled_from(SYMPTOM_ORDER + ("flu",)),
        "pain": st.none() | st.integers(min_value=-1, max_value=11),
        "pain_location": st.none() | st.sampled_from(["knee", "lower_back"]),
        "sharp": st.none() | st.booleans(),
    }
)


def status_of(ids, rec, today):
    """A full status as daily_status_from builds the fields the cap stage reads, from flag ids and recovery."""
    flags = [ds._flag(i, ds.THRESHOLDS) for i in ids]
    recovery = dict(rec, hrv=None)
    level, reason = ds.level_and_reason(flags, recovery)
    code = ds.recommend(level, flags, today)
    return {
        "kind": "daily_status",
        "date": DAY,
        "level": level,
        "level_en": ds.LEVEL_EN[level],
        "level_reason": reason,
        "recommendation": code,
        "recommendation_en": ds.recommendation_en(code, today),
        "recovery": recovery,
        "today": copy.deepcopy(today),
        "flags": flags,
        "in_range": [i for i in ds.FLAG_LEVELS if i not in ids][:3],
        "missing": [],
    }


def capped(status, pain, record, hard_left):
    out = copy.deepcopy(status)
    ds.apply_caps(out, copy.deepcopy(pain), copy.deepcopy(record), plan_hard_left=hard_left, swap_key="k")
    return out


@unittest.skipUnless(HAVE_HYPOTHESIS, NEEDS_HYPOTHESIS)
class CapStageProperties(unittest.TestCase):
    @settings(**PROPS)
    @given(flag_ids, recoveries, todays, pains, checkins, st.booleans())
    def test_a_cap_never_raises_the_advice(self, ids, rec, today, pain, record, hard_left):
        status = status_of(ids, rec, today)
        out = capped(status, pain, record, hard_left)
        self.assertGreaterEqual(RANK[out["recommendation"]], RANK[status["recommendation"]])
        caps = out.get("caps", [])
        if any(c["cap"] == "rest" for c in caps):
            self.assertEqual(out["recommendation"], "rest")  # rest is absorbing
        if caps:
            self.assertEqual(out["recommendation_uncapped"], status["recommendation"])
            changed = [c for c in caps if c["changed"]]
            self.assertEqual(bool(changed), out["recommendation"] != status["recommendation"])
        self.assertEqual(out["recommendation_en"], ds.recommendation_en(out["recommendation"], today))

    @settings(**PROPS)
    @given(flag_ids, recoveries, todays, pains, checkins, st.booleans())
    def test_flags_level_and_in_range_never_change(self, ids, rec, today, pain, record, hard_left):
        status = status_of(ids, rec, today)
        out = capped(status, pain, record, hard_left)
        for key in ("level", "level_en", "level_reason", "flags", "in_range", "missing", "recovery", "today"):
            self.assertEqual(out[key], status[key], key)

    @settings(**PROPS)
    @given(flag_ids, recoveries, todays, st.booleans())
    def test_no_check_in_and_no_pain_change_nothing(self, ids, rec, today, hard_left):
        status = status_of(ids, rec, today)
        self.assertEqual(capped(status, None, None, hard_left), status)
        # a stored check-in that sets no cap changes nothing either
        quiet = {"feel": 4, "legs": "sore", "symptoms": "none", "pain": 3, "pain_location": "knee", "sharp": False}
        self.assertEqual(capped(status, None, quiet, hard_left), status)

    @settings(**PROPS)
    @given(flag_ids, recoveries, todays, pains, checkins, st.booleans(), st.data())
    def test_a_worse_check_in_is_never_looser(self, ids, rec, today, pain, record, hard_left, data):
        record = ds.checkin_out(record) or ds.checkin_out({})
        worse = dict(record)
        which = data.draw(st.sampled_from(["symptoms", "pain", "sharp", "feel"]))
        if which == "symptoms":
            at = SYMPTOM_ORDER.index(record["symptoms"])
            worse["symptoms"] = data.draw(st.sampled_from(SYMPTOM_ORDER[at:]))
        elif which == "pain":
            worse["pain"] = data.draw(st.integers(min_value=record["pain"] or 0, max_value=10))
        elif which == "sharp":
            worse["sharp"] = True
        else:
            worse["feel"] = data.draw(st.integers(min_value=1, max_value=record["feel"] or 5))
        status = status_of(ids, rec, today)
        better_code = capped(status, pain, record, hard_left)["recommendation"]
        worse_code = capped(status, pain, worse, hard_left)["recommendation"]
        self.assertGreaterEqual(RANK[worse_code], RANK[better_code], (record, worse))

    @settings(**PROPS)
    @given(flag_ids, recoveries, todays, pains, checkins, st.booleans())
    def test_the_stage_twice_is_the_stage_once(self, ids, rec, today, pain, record, hard_left):
        once = capped(status_of(ids, rec, today), pain, record, hard_left)
        self.assertEqual(capped(once, pain, record, hard_left), once)


@unittest.skipUnless(HAVE_HYPOTHESIS, NEEDS_HYPOTHESIS)
class LevelReasonProperties(unittest.TestCase):
    @settings(**PROPS)
    @given(flag_ids, recoveries, st.randoms(use_true_random=False))
    def test_level_reason_matches_level_of(self, ids, rec, rnd):
        rnd.shuffle(ids)  # any order in, FLAG_LEVELS order out
        flags = [ds._flag(i, ds.THRESHOLDS) for i in ids]
        level, reason = ds.level_and_reason(flags, rec)
        self.assertEqual(level, ds.level_of(flags, rec))
        reds = [i for i in ds.FLAG_LEVELS if i in ids and ds.FLAG_LEVELS[i] == "red"]
        yellows = [i for i in ds.FLAG_LEVELS if i in ids and ds.FLAG_LEVELS[i] == "yellow"]
        counted = {
            "red_flag": reds,
            "no_sleep_or_readiness": [],
            "three_yellow_flags": yellows,
            "yellow_flags": yellows,
            "no_flags": [],
        }
        self.assertEqual(reason["flags"], counted[reason["code"]])
        expected_level = {
            "red_flag": "red",
            "no_sleep_or_readiness": "incomplete",
            "three_yellow_flags": "red",
            "yellow_flags": "yellow",
            "no_flags": "green",
        }
        self.assertEqual(level, expected_level[reason["code"]])
        if reds:
            self.assertEqual(reason["code"], "red_flag")
        elif rec["sleep_hours"] is None and rec["readiness"] is None:
            self.assertEqual(reason["code"], "no_sleep_or_readiness")
        else:
            self.assertEqual(
                reason["code"], "three_yellow_flags" if len(yellows) >= 3 else "yellow_flags" if yellows else "no_flags"
            )


if __name__ == "__main__":
    unittest.main()
