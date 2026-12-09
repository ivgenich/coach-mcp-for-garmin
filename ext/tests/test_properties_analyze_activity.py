"""Property-based tests (Hypothesis) for analyze_activity's pure rules:

    cd ext && python3 -m unittest discover -s tests -t tests -p "test_properties_analyze_activity.py" -v

Generated laps, workouts and pool lengths: reps keep the laps' order, a rep without a target is null with a
"missing" entry naming its lap, and a concise answer stays under the token cap however many laps or lengths.
Skipped ("needs hypothesis") where hypothesis is not installed; derandomized, no example database.
"""

import unittest

import analyze_activity as aa
import status_common as sc

from test_hyp_support import given, HAVE_HYPOTHESIS, HealthCheck, NEEDS_HYPOTHESIS, settings, st

PROPS = dict(
    max_examples=150, deadline=None, derandomize=True, database=None, suppress_health_check=[HealthCheck.too_slow]
)

ACTIVITY = {
    "ride": {"activityTypeDTO": {"typeKey": "virtual_ride"}, "summaryDTO": {"startTimeLocal": "2026-03-17T18:00:00.0"}},
    "run": {"activityTypeDTO": {"typeKey": "running"}, "summaryDTO": {"startTimeLocal": "2026-03-17T18:00:00.0"}},
    "swim": {"activityTypeDTO": {"typeKey": "lap_swimming"}, "summaryDTO": {"startTimeLocal": "2026-03-17T07:00:00.0"}},
}

if HAVE_HYPOTHESIS:
    lap_values = st.tuples(
        st.sampled_from([30.0, 40.0, 60.0, 120.0, 180.0, 300.0]),  # seconds
        st.one_of(st.none(), st.floats(min_value=50, max_value=400)),  # power
        st.one_of(st.none(), st.integers(min_value=80, max_value=190)),  # HR
    )
    # (interval?, has a target, low watts)
    step_values = st.tuples(st.booleans(), st.booleans(), st.integers(min_value=100, max_value=300))
    lengths = st.lists(
        st.tuples(
            st.floats(min_value=0.0, max_value=80.0),  # seconds (0: a broken length)
            st.one_of(st.none(), st.integers(min_value=0, max_value=40)),  # strokes
            st.sampled_from(["FREESTYLE", "FREESTYLE", "BREASTSTROKE", "DRILL", None]),
        ),
        min_size=1,
        max_size=6,
    )
else:  # pragma: no cover - the tests below are skipped
    lap_values = step_values = lengths = None


def ride_laps(values):
    return [
        {"n": i + 1, "seconds": s, "meters": s * 8.0, "speed": 8.0, "power": p, "hr": hr, "hr_max": hr,
         "step_index": None, "intensity": None, "lengths": []}
        for i, (s, p, hr) in enumerate(values)
    ]  # fmt: skip


def workout(steps, laps):
    out = []
    for i, ((interval, has_target, low), lap) in enumerate(zip(steps, laps)):
        step = {"order": i + 1, "type": "interval" if interval else "recovery", "end_condition": "time",
                "end_condition_value": lap["seconds"]}  # fmt: skip
        if has_target:
            step.update(target_type="power.zone", target_value_low=low, target_value_high=low + 10)
        out.append(step)
    return {"segments": [{"steps": out}]}


@unittest.skipUnless(HAVE_HYPOTHESIS, NEEDS_HYPOTHESIS)
class Properties(unittest.TestCase):
    @settings(**PROPS)
    @given(st.lists(lap_values, min_size=1, max_size=120), st.data())
    def test_reps_keep_the_lap_order_and_targetless_reps_are_listed(self, values, data):
        laps = ride_laps(values)
        linked = data.draw(st.booleans())
        cur = (
            workout(data.draw(st.lists(step_values, min_size=len(laps), max_size=len(laps))), laps) if linked else None
        )
        out = aa.analysis_from({"activity": ACTIVITY["ride"], "laps": laps, "workout": cur}, "detailed")
        reps = out["rep_list"]
        self.assertEqual([r["lap"] for r in reps], sorted({r["lap"] for r in reps}))
        sets = [r["set"] for r in reps if r["set"] is not None]
        self.assertEqual(sets, sorted(sets))
        for number in set(sets):  # a set is a run of consecutive reps
            idx = [i for i, r in enumerate(reps) if r["set"] == number]
            self.assertEqual(idx, list(range(idx[0], idx[-1] + 1)))
        targetless = [r["lap"] for r in reps if r["target"] is None]
        for r in reps:
            if r["target"] is None:
                self.assertIsNone(r["pct"])
                self.assertIsNone(r["band"])
        if targetless:
            entry = next((m for m in out["missing"] if m["field"] == "reps.target"), None)
            self.assertIsNotNone(entry, out["missing"])
            if out["workout"]["linked"]:
                self.assertIn(str(targetless[0]), entry["reason"])

    @settings(**PROPS)
    @given(st.lists(lap_values, min_size=1, max_size=300), st.sampled_from(["ride", "run"]))
    def test_concise_rides_and_runs_stay_under_the_cap(self, values, sport):
        laps = ride_laps(values)
        out = aa.analysis_from({"activity": ACTIVITY[sport], "laps": laps}, "concise")
        self.assertLessEqual(aa.approx_tokens(sc.compact_json(out)), aa.CONCISE_MAX_TOKENS)

    @settings(**PROPS)
    @given(st.lists(st.tuples(lengths, st.floats(min_value=0, max_value=400)), min_size=1, max_size=120))
    def test_concise_swims_stay_under_the_cap_and_count_every_length(self, rows):
        laps, count = [], 0
        for items, rest in rows:
            lens = []
            for t, strokes, stroke in items:
                count += 1
                lens.append({"duration": t or None, "distance": 25.0 if t else 0.0, "totalNumberOfStrokes": strokes,
                             "swimStroke": stroke})  # fmt: skip
            meters = 25.0 * sum(1 for x in lens if x["distance"])
            laps.append({"duration": sum(t for t, _, _ in items) or 1.0, "distance": meters, "lengthDTOs": lens})
            laps.append({"duration": rest or 1.0, "distance": 0.0, "lengthDTOs": [{"duration": rest or 1.0}]})
            count += 1
        norm = aa.laps_from_splits({"lapDTOs": laps})
        out = aa.analysis_from({"activity": ACTIVITY["swim"], "laps": norm}, "concise")
        self.assertLessEqual(aa.approx_tokens(sc.compact_json(out)), aa.CONCISE_MAX_TOKENS)
        self.assertEqual(sum(out["swim"]["lengths"].values()), count)
        detailed = aa.analysis_from({"activity": ACTIVITY["swim"], "laps": norm}, "detailed")
        self.assertEqual(len(detailed["lengths"]), min(count, aa.RULES["detailed_rows_max"]))


if __name__ == "__main__":
    unittest.main()
