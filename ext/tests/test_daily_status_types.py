"""Garmin's answers with values of another type: get_daily_status never fails on them (1.4.5).

One value of one answer (every place in the fixtures, at most two items of a list) is replaced by a value of another
type or an absurd number. The report must still be built, be valid JSON (no NaN) and render its text. The test takes
every STEP-th of the replacements, so it is the same set each run; STEP = 1 is all of them (about 12,000 a report,
half a minute). The other builders' test is test_properties_type_mutation.py.

    cd ext && python3 -m unittest discover -s tests -t tests -p test_daily_status_types.py

Standard library only.
"""

from __future__ import annotations

import copy
import json
import unittest

from test_daily_status_support import (
    DAY,
    FakeClient,
    build,
    hard_today,
    plan_client,
    range_schedule,
    setUpModule as setUpModule,
    tearDownModule as tearDownModule,
)

STEP = 37  # a prime that shares no factor with len(BAD): every place and every bad value has its turn
BAD = (None, True, "", "x\x00", [], {}, ["a"], {"a": 1}, -1, float("nan"), float("inf"), 10**400, 1e300, "2026-13-45")


def places(value, path=()):
    yield path
    if isinstance(value, dict):
        for key in value:
            yield from places(value[key], path + (key,))
    elif isinstance(value, list):
        for i in range(min(len(value), 2)):
            yield from places(value[i], path + (i,))


def replaced(value, path, bad):
    if not path:
        return bad
    out = copy.deepcopy(value)
    at = out
    for key in path[:-1]:
        at = at[key]
    at[path[-1]] = bad
    return out


class AnyTypeAnywhere(unittest.TestCase):
    def report(self, data, **kw):
        out = build(FakeClient(data), text_format="markdown", **kw)
        json.dumps(out, allow_nan=False)
        self.assertTrue(out["text"])
        return out

    def test_no_value_of_another_type_fails_the_report(self):
        ranges = dict(plan_client().data, schedule=range_schedule())
        for name, data, kw in (
            ("plan", plan_client().data, {}),
            ("hard", hard_today().data, {}),
            ("ranges", ranges, {}),
            ("probe", plan_client().data, {"probe": True}),
        ):
            cases = [(key, path, bad) for key in data for path in places(data[key]) for bad in BAD]
            for key, path, bad in cases[::STEP]:
                with self.subTest(report=name, answer=key, place=path, value=repr(bad)[:20]):
                    self.report(dict(data, **{key: replaced(data[key], path, bad)}), **kw)

    def test_the_places_that_failed_before(self):
        """Each raised TypeError, OverflowError or gave a NaN until 1.4.4."""
        data = plan_client().data
        entry = ("data", "workoutScheduleSummariesScalar", 0)
        for bad in ([], {}, ["a"], {"a": 1}):
            with self.subTest(bad=bad):
                out = self.report(
                    dict(data, **{f"readiness:{DAY}": self.put(data, f"readiness:{DAY}", (0, "inputContext"), bad)})
                )
                self.assertIsNone(out["recovery"]["readiness_context"])
                self.report(
                    dict(data, **{f"activities:{DAY}": self.put(data, f"activities:{DAY}", (0, "activityId"), bad)})
                )
                self.report(dict(data, schedule=self.put(data, "schedule", entry + ("workoutId",), bad)))
                out = self.report(
                    dict(data, schedule=self.put(data, "schedule", entry + ("associatedActivityId",), bad))
                )
                self.assertEqual(self.done(out), self.done(self.report(data)))  # no link: judged as any other workout
        for bad in (float("nan"), float("inf"), 10**400):
            with self.subTest(bad=repr(bad)[:20]):
                key = f"readiness:{DAY}"
                out = self.report(dict(data, **{key: self.put(data, key, (0, "recoveryTime"), bad)}))
                self.assertIsNone(out["recovery"]["recovery_hours"])
                self.assertIn("recovery.recovery_hours", out["missing"])

    def put(self, data, key, path, bad):
        return replaced(data[key], path, bad)

    def done(self, out):
        return [w["completed"] for w in out["today"]]


if __name__ == "__main__":
    unittest.main()
