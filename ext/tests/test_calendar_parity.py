"""Calendar/IO parity (1.2.0 app test, 1.5 and item 1): the same calendar workout read by plan_tools (the plan's
fixed sessions) and by get_daily_status gets the same hard and long class. Before, the plans judged a calendar
workout by its name alone (fixed_sessions passed no workout details), so a structured workout another coach wrote
could be hard in get_daily_status and easy in the plan, or the other way round. Fictional workouts and thresholds
(the daily_status fixtures). The workout-detail cases need upstream garmin_mcp (its workout curation), as
get_daily_status does; the name-only cases run on the standard library."""

from __future__ import annotations

import asyncio
import copy
import datetime as dt
import unittest

import test_daily_status as tds  # its fixtures and fake client (and mcp2_compat's finder)

import daily_status as ds
import plan_tools as pt

DAY = dt.date.fromisoformat(tds.DAY)
FARTLEK_ID, LONG_ID, SHORT_HARD_ID = 7779001, 7779002, 7779003


def _raw_step(kind, end, value, target=None, low=None, high=None, order=None):
    out = {
        "type": "ExecutableStepDTO",
        "stepOrder": order,
        "stepType": {"stepTypeKey": kind},
        "endCondition": {"conditionTypeKey": end},
        "endConditionValue": value,
        "targetType": {"workoutTargetTypeKey": target or "no.target"},
        "targetValueOne": low,
        "targetValueTwo": high,
    }
    return out


def _raw_repeat(n, *steps):
    return {
        "type": "RepeatGroupDTO",
        "stepType": {"stepTypeKey": "repeat"},
        "numberOfIterations": n,
        "endCondition": {"conditionTypeKey": "iterations"},
        "endConditionValue": float(n),
        "workoutSteps": list(steps),
    }


def _raw_run(secs, metres, *steps):
    return {
        "workoutName": "x",
        "sportType": {"sportTypeKey": "running"},
        "estimatedDurationInSecs": secs,
        "estimatedDistanceInMeters": metres,
        "workoutSegments": [{"segmentOrder": 1, "sportType": {"sportTypeKey": "running"}, "workoutSteps": list(steps)}],
    }


# A fartlek whose fast bits add up to 800 m at 105% of the fictional threshold speed (3.7 m/s): under the 1000 m of
# hard work a hard workout needs, so it is easy by its steps (and long by its 90 minutes) in both tools.
FARTLEK = _raw_run(
    5400,
    15000.0,
    _raw_step("warmup", "time", 900.0, "pace.zone", 2.4, 2.6),
    _raw_repeat(
        8,
        _raw_step("interval", "distance", 100.0, "pace.zone", 3.8, 4.0),
        _raw_step("recovery", "distance", 100.0, "pace.zone", 2.3, 2.5),
    ),
    _raw_step("cooldown", "lap.button", None, "pace.zone", 2.4, 2.6),
)
# 2 x 10 min at 95% of the threshold speed inside a 70-minute run: hard by its steps, not long.
SHORT_HARD = _raw_run(
    4200,
    12000.0,
    _raw_step("warmup", "time", 900.0),
    _raw_repeat(2, _raw_step("interval", "time", 600.0, "pace.zone", 3.45, 3.6), _raw_step("recovery", "time", 180.0)),
    _raw_step("cooldown", "lap.button", None),
)
# A steady 2 h 20 run at easy paces: long, not hard.
LONG = _raw_run(8400, 26000.0, _raw_step("interval", "time", 8400.0, "pace.zone", 2.9, 3.1))

CASES = [  # (calendar entry, workout payload or None)
    (tds.entry("Fartlek 8 x 100", secs=5400, meters=15000.0, workoutId=FARTLEK_ID), FARTLEK),
    (tds.entry("Progression run", secs=4200, meters=12000.0, workoutId=SHORT_HARD_ID), SHORT_HARD),
    (tds.entry("Sunday run", secs=8400, meters=26000.0, workoutId=LONG_ID), LONG),
    (tds.entry("Threshold run", secs=3600, workoutId=tds.THRESHOLD_ID), None),
    (tds.entry("Easy aerobic run", secs=2880, workoutId=tds.EASY_ID), None),
    (tds.entry("Threshold 4x8", "cycling", secs=4080, workoutId=tds.RANGE_RIDE_ID), None),
    (tds.entry("Aerobic pace run", secs=3000, meters=9000.0, workoutId=tds.RANGE_RUN_ID), None),
    (tds.entry("Technique swim", "swimming", meters=2000.0, workoutId=tds.SWIM_ID), None),
    (tds.entry("Fartlek in the park", secs=3000), None),  # no workout id: judged by name in both
]


class PlanClient(tds.FakeClient):
    """get_daily_status's fake Garmin with what plan_tools.fetch_snapshot also calls (no activity history)."""

    def connectapi(self, path, params=None):
        if path == self.garmin_connect_activities and params and params.get("startDate") != params.get("endDate"):
            return self._serve("plan_activities", [])
        return super().connectapi(path, params)

    def get_race_predictions(self):
        return self._serve("race_predictions", {})

    def get_max_metrics(self, d):
        return self._serve(f"max_metrics:{d}", [])


def _client(e, payload):
    data = tds.default_data()
    data["schedule"] = {"data": {"workoutScheduleSummariesScalar": [copy.deepcopy(e)]}}
    if payload is not None:
        data[f"workout:{e['workoutId']}"] = payload
    return PlanClient(data)


def _daily(e, payload):
    out = tds.build(_client(e, payload))
    return out["today"][0]


def _plan(e, payload, sports=("run",)):
    snap = asyncio.run(
        pt.fetch_snapshot(_client(e, payload), DAY, DAY + dt.timedelta(days=120), own_ids=set(), sports=sports)
    )[0]
    return snap.fixed[0]


class Parity(unittest.TestCase):
    @unittest.skipUnless(tds.HAVE_UPSTREAM, tds.NEEDS_UPSTREAM)
    def test_same_workout_same_class_in_both_tools(self):
        for e, payload in CASES:
            with self.subTest(workout=e["workoutName"]):
                daily = _daily(e, payload)
                fixed = _plan(e, payload)
                self.assertEqual((fixed.hard, fixed.long), (daily["hard"], daily["long"]))
                self.assertEqual(fixed.basis, "steps" if daily["structured"] else "name")
                self.assertEqual(fixed.km, daily["km"])

    @unittest.skipUnless(tds.HAVE_UPSTREAM, tds.NEEDS_UPSTREAM)
    def test_the_steps_decide_not_the_name(self):
        # "Fartlek" is a hard keyword by name; its steps hold too little hard work, so both tools call it easy
        fartlek = _plan(*CASES[0])
        self.assertEqual((fartlek.hard, fartlek.long, fartlek.basis), (False, True, "steps"))
        self.assertTrue(ds.hard_from_name("Fartlek 8 x 100")[0])
        hard = _plan(*CASES[1])
        self.assertEqual((hard.hard, hard.long, hard.basis), (True, False, "steps"))

    @unittest.skipUnless(tds.HAVE_UPSTREAM, tds.NEEDS_UPSTREAM)
    def test_a_ride_power_target_reads_the_ftp_in_a_run_plan(self):
        # a run plan does not read the cycling FTP for itself; a calendar ride's power target needs it
        e, payload = CASES[5]
        client = _client(e, payload)
        snap = asyncio.run(pt.fetch_snapshot(client, DAY, DAY + dt.timedelta(days=120), own_ids=set()))[0]
        self.assertTrue(snap.fixed[0].hard)
        self.assertIn("cycling_ftp", client.calls)

    @unittest.skipUnless(tds.HAVE_UPSTREAM, tds.NEEDS_UPSTREAM)
    def test_details_only_for_the_first_two_weeks_within_the_budget(self):
        data = tds.default_data()
        items = [
            tds.entry(
                "Long run", secs=8400, meters=26000.0, workoutId=LONG_ID, date=(DAY + dt.timedelta(days=k)).isoformat()
            )
            for k in range(0, 30, 2)
        ]
        items += [
            tds.entry(
                f"Run {k}", secs=3000, workoutId=SHORT_HARD_ID + 10 + k, date=(DAY + dt.timedelta(days=k)).isoformat()
            )
            for k in range(1, 14, 1)
        ]
        data["schedule"] = {"data": {"workoutScheduleSummariesScalar": items}}
        data[f"workout:{LONG_ID}"] = LONG
        client = PlanClient(data)
        snap = asyncio.run(pt.fetch_snapshot(client, DAY, DAY + dt.timedelta(days=120), own_ids=set()))[0]
        reads = [c for c in client.calls if c.startswith("workout:")]
        # the same workout once; at most MAX_CALENDAR_DETAILS reads; nothing from day 14 on
        self.assertEqual(len(reads), len(set(reads)))
        self.assertLessEqual(len(reads), pt.MAX_CALENDAR_DETAILS)
        late = [f for f in snap.fixed if f.date >= DAY + dt.timedelta(days=pt.CALENDAR_DETAIL_DAYS)]
        self.assertTrue(late)
        self.assertTrue(all(f.basis == "name" for f in late))
        self.assertTrue(all(f.long for f in snap.fixed if f.km == 26.0))


class NameAndKm(unittest.TestCase):
    """The standard-library part: details handed in decide hard; km and the basis are carried."""

    def test_details_given_decide_hard_and_km_is_carried(self):
        e = tds.entry("Fartlek", secs=5400, meters=15000.0, workoutId=FARTLEK_ID, date=tds.DAY)
        cur = tds.curated(
            tds.step("warmup", value=900.0),
            tds.repeat(
                2,
                tds.step("interval", value=600.0, target="pace.zone", low=3.45, high=3.6),
                tds.step("recovery", value=180.0),
            ),
        )
        with_steps = pt.fixed_sessions([e], tds.ATHLETE, set(), {0: cur})[0]
        by_name = pt.fixed_sessions([e], tds.ATHLETE, set())[0]
        self.assertEqual((with_steps.hard, with_steps.basis, with_steps.km), (True, "steps", 15.0))
        self.assertEqual((by_name.hard, by_name.basis, by_name.km), (True, "name", 15.0))  # "fartlek" by name
        easy = tds.curated(tds.step("interval", value=5400.0, target="pace.zone", low=2.6, high=2.9))
        self.assertEqual(pt.fixed_sessions([e], tds.ATHLETE, set(), {0: easy})[0].hard, False)

    def test_name_keywords_of_rules_version_2(self):
        for name in ("Fartlek", "45' progression run", "Tempo"):
            self.assertTrue(ds.hard_from_name(name)[0], name)
        self.assertFalse(ds.hard_from_name("Easy run")[0])
        self.assertGreaterEqual(ds.RULES_VERSION, 2)  # the name keywords came with rules v2


if __name__ == "__main__":
    unittest.main()
