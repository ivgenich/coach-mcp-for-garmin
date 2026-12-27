"""Tests for analyze_activity's link to a planned workout done on another day than planned."""

from __future__ import annotations

import asyncio
import json
import unittest
from unittest import mock

import analyze_activity as aa
import daily_status as ds

import test_analyze_support as sup

NAME = "Synthetic Zwift workout"
DAY = "2026-03-17"  # the fixture ride's day


class MovedWorkout(unittest.TestCase):
    """The linked ride of the fixtures, with Garmin's own link taken off and the workout on `planned`."""

    def analyse(self, *planned, name=NAME, workout_id=None, **over):
        data = sup.fixture("ride_zwift_linked")
        activity = data["responses"]["get_activity"]
        activity["activityName"] = name
        if workout_id is not None:
            activity["metadataDTO"]["associatedWorkoutId"] = workout_id
        base = data["responses"]["query_garmin_graphql"]["data"]["workoutScheduleSummariesScalar"][0]
        entries = [dict(base, associatedActivityId=None, scheduleDate=day, **over) for day in planned]
        client = sup.FakeClient(data)
        queries = []

        def calendar(query):
            queries.append(query["query"])
            return {"data": {"workoutScheduleSummariesScalar": entries}}

        with (
            mock.patch.object(ds, "_upstream", sup.upstream),
            mock.patch.object(client, "query_garmin_graphql", calendar),
        ):
            out = asyncio.run(aa.build_analysis(client, data["activity_id"]))
        self.assertEqual(len(queries), 1)
        self.assertIn('startDate:"2026-03-15", endDate:"2026-03-18"', queries[0])
        return out

    def assert_not_linked(self, out):
        self.assertEqual(out["workout"], {"linked": False, "match": None})
        self.assertIn("workout", {m["field"] for m in out["missing"]})

    def test_a_ride_done_a_day_early_gets_its_targets(self):
        out = self.analyse("2026-03-18")
        self.assertTrue(out["workout"]["linked"])
        self.assertEqual(out["workout"]["planned_date"], "2026-03-18")
        self.assertTrue(all(s["target"] for s in out["sets"]))

    def test_zwift_puts_its_name_before_the_workouts(self):
        """Every workout ridden in Zwift comes to Garmin as "Zwift - <name>"; the calendar has the name alone."""
        for name in ("Zwift - " + NAME, "  Zwift  -  " + NAME):
            with self.subTest(name=name):
                out = self.analyse("2026-03-18", name=name)
                self.assertEqual(out["workout"]["planned_date"], "2026-03-18")
                self.assertTrue(all(s["target"] for s in out["sets"]))
        both = self.analyse("2026-03-18", name="Zwift - " + NAME, workoutName="Zwift - " + NAME)
        self.assertTrue(both["workout"]["linked"])
        long = "Long name " * 30  # longer than a name is kept: the prefix goes first, so both are cut at the same place
        self.assertTrue(self.analyse("2026-03-18", name="Zwift - " + long, workoutName=long)["workout"]["linked"])

    def test_only_zwifts_prefix_is_left_out(self):
        for name in (
            "Zwift - ",
            "Zwift",
            "Zwift - Another ride",
            "Morning - " + NAME,
            NAME + " - Zwift",
            "Zwift" + NAME,
        ):
            with self.subTest(name=name):
                self.assert_not_linked(self.analyse("2026-03-18", name=name))
        self.assert_not_linked(self.analyse("2026-03-18", name="Zwift - ", workoutName="Zwift - "))

    def test_a_ride_done_late_and_one_named_by_its_workout_id(self):
        self.assertEqual(self.analyse("2026-03-15")["workout"]["planned_date"], "2026-03-15")
        by_id = self.analyse("2026-03-18", name="Other", workout_id=9200000001)
        self.assertEqual(by_id["workout"]["planned_date"], "2026-03-18")

    def test_on_its_own_day_the_answer_has_no_planned_date(self):
        out = self.analyse(DAY, name="Any name")
        self.assertTrue(out["workout"]["linked"])
        self.assertNotIn("planned_date", out["workout"])

    def test_the_days_own_workout_wins(self):
        self.assertNotIn("planned_date", self.analyse("2026-03-16", DAY)["workout"])

    def test_no_link_without_the_same_name_or_when_two_have_it(self):
        self.assert_not_linked(self.analyse("2026-03-18", name="Another ride"))
        self.assert_not_linked(self.analyse("2026-03-18", name=None))
        self.assert_not_linked(self.analyse("2026-03-16", "2026-03-18"))

    def test_no_link_to_another_sport_or_a_workout_already_done(self):
        self.assert_not_linked(self.analyse("2026-03-18", workoutType="running"))
        data = sup.fixture("ride_zwift_linked")
        entry = {
            "scheduleDate": "2026-03-18",
            "workoutType": "cycling",
            "workoutName": NAME,
            "associatedActivityId": 5,
        }
        activity = dict(data["responses"]["get_activity"], activityName=NAME)
        self.assertIsNone(aa.fetch._link_entry([entry], activity, 9100000002, "bike", DAY)[0])

    def test_the_name_is_never_in_the_answer(self):
        self.assertNotIn(NAME, json.dumps(self.analyse("2026-03-18")))


if __name__ == "__main__":
    unittest.main()
