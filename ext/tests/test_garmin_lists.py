"""Tests for garmin_lists and for what the reports say when one of Garmin's values cannot be read. Stdlib only:

    cd ext && python3 -m unittest discover -s tests -t tests -p test_garmin_lists.py -v

test_properties_type_mutation.py tries every field; these name the cases that matter and the exact answers.
"""

import copy
import json
import logging
import unittest

import analyze_activity as aa
import course_profile
import garmin_lists as gl
import status_common as sc

import test_analyze_activity as analyze
import test_analyze_support as analyze_support
import test_compare_periods as compare
import test_weekly_status as weekly

LOG = logging.getLogger("garmin_ext.status")


class Readers(unittest.TestCase):
    def test_absent_is_zero_and_a_wrong_type_is_not_known(self):
        for value, want in (
            (None, (0.0, True)),
            ("", (0.0, True)),
            (90.5, (90.5, True)),
            (-1, (0.0, True)),
            (0, (0.0, True)),
        ):
            self.assertEqual(gl.amount(value), want)
        for value in ("90", " ", True, [], {}, [90], {"value": 90}, float("inf"), float("nan"), 1e308, 10**400):
            self.assertEqual(gl.amount(value), (0.0, False), value)

    def test_a_list_is_told_from_a_shape_that_holds_none(self):
        one = [{"activityId": 1}]
        for raw in (one, {"activityList": one}, {"activities": one}, {"activityList": [], "activities": one}):
            self.assertEqual(gl.activity_items(raw), one)
        for raw in (None, "", [], {}, {"activityList": []}, {"activityList": None}, {"activityList": ""}):
            self.assertEqual(gl.activity_items(raw), [])
        for raw in (5, 0, "x", True, {"items": one}, {"activityList": 5}, {"activityList": {}}):
            self.assertIsNone(gl.activity_items(raw), raw)

    def test_an_id_of_nothing_is_absent(self):
        for value in (None, 0, "", 5, "5"):
            self.assertFalse(gl.odd_id(value), value)
        for value in ("x", -5, True, False, [], {}, 1.5, "0x5", 10**400):
            self.assertTrue(gl.odd_id(value), value)
        for value in (None, 0, "", False, [], {}):
            self.assertIsNone(gl.list_id(value), value)  # two activities without an id are no doubles

    def test_the_log_line_holds_counts_only(self):
        items = [weekly.activity("2026-03-03 07:00:00"), weekly.activity(["SECRET-DAY"])]
        with self.assertLogs(LOG, "WARNING") as logs:
            self.assertFalse(gl.readable_activities(items, weekly.TZ, LOG))
        self.assertIn("1 of 2 activities", logs.output[0])
        self.assertNotIn("SECRET-DAY", logs.output[0])


def weekly_with(change):
    fx = copy.deepcopy(weekly.FX)
    change(fx)
    return weekly.build(weekly.FakeClient(fx))


def this_week_run(fx):
    return next(
        a
        for a in fx["activities"]
        if a["startTimeLocal"][:10] >= "2026-03-01" and "running" in a["activityType"]["typeKey"]
    )


class Weekly(unittest.TestCase):
    def test_an_odd_duration_costs_the_totals_it_belongs_to(self):
        plain = weekly.build()
        out = weekly_with(lambda fx: this_week_run(fx).update(duration="3600"))
        volume = out["volume"]
        self.assertIsNone(volume["run"]["hours"])
        self.assertIsNone(volume["total_hours"])
        self.assertIsNone(volume["change_pct"])
        self.assertEqual(volume["run"]["km"], plain["volume"]["run"]["km"])
        self.assertEqual(volume["bike"], plain["volume"]["bike"])
        self.assertLessEqual({"volume.run.hours", "volume.total_hours", "long_session"}, set(out["missing"]))
        self.assertNotIn("volume", out["missing"])
        for section in ("hrv", "sleep", "load", "body", "gear"):
            self.assertEqual(out[section], plain[section])

    def text(self, kind, **change):
        def one(fx):
            next(
                a
                for a in fx["activities"]
                if a["startTimeLocal"][:10] >= "2026-03-01" and kind in a["activityType"]["typeKey"]
            ).update(change)

        fx = copy.deepcopy(weekly.FX)
        one(fx)
        text = weekly.build(weekly.FakeClient(fx), text_format="markdown")["text"]
        return text.replace("\\", "")

    def test_the_text_keeps_the_other_sports(self):
        plain = weekly.build(text_format="markdown")["text"].split("\n")
        text = self.text("strength", duration="x").split("\n")
        gone = [line for line in plain if line not in text]
        new = [line for line in text if line not in plain]
        self.assertEqual([line.split(":")[0] for line in gone], ["- Other", "- Total"], gone)
        self.assertEqual([line.split(":")[0] for line in new], ["- Other", "- Total", "- Not known"], new)
        self.assertIn("Run: 25.7 km", "\n".join(text))
        self.assertIn("Other: no data", new[0])
        self.assertIn("Total: no data (last week: ", new[1])
        self.assertEqual(new[2], "- Not known: other hours, total hours (Garmin sent a value that could not be read)")

    def test_the_text_names_an_unreadable_distance_and_long_session(self):
        text = self.text("running", distance=[1])
        self.assertIn("Run: no data · ", text)
        self.assertIn("- Not known: run km (Garmin sent", text)
        text = self.text("running", duration=[1])
        self.assertIn("- Not known: run hours, total hours (Garmin sent", text)
        self.assertIn("- Long session: no data", text)

    def test_the_text_without_any_volume_says_so(self):
        with self.assertLogs("garmin_ext.plans", "WARNING"):
            text = self.text("running", startTimeLocal=5, startTimeGMT=5)
        self.assertIn("- Volume: no data", text)
        self.assertNotIn("Not known", text)

    def test_an_activity_without_a_readable_day_leaves_no_volume(self):
        with self.assertLogs("garmin_ext.plans", "WARNING"):
            out = weekly_with(lambda fx: this_week_run(fx).update(startTimeLocal=5, startTimeGMT=5))
        self.assertIsNone(out["volume"]["total_hours"])
        self.assertIn("volume", out["missing"])

    def test_an_odd_night_is_named(self):
        with self.assertLogs("garmin_ext.plans", "WARNING"):
            out = weekly_with(lambda fx: fx["sleep"]["2026-03-05"]["dailySleepDTO"].update(sleepTimeSeconds="6 h"))
        self.assertIn("sleep.2026-03-05", out["missing"])

    def test_another_devices_load_is_never_shown_for_an_unreadable_record(self):
        def change(fx):
            latest = fx["training_status"]["2026-03-07"]["mostRecentTrainingStatus"]["latestTrainingStatusData"]
            first = next(k for k, v in latest.items() if v.get("primaryTrainingDevice") is True)
            latest[first] = "gone"

        out = weekly_with(change)
        self.assertIsNone(out["load"]["acute"])
        self.assertIn("load.acute", out["missing"])


def without_link(link):
    def change(fx):
        for item in fx["schedule"]["data"]["workoutScheduleSummariesScalar"]:
            if item.get("associatedActivityId") is None:
                item["associatedActivityId"] = link

    return change


def timeless(report):
    """The report without its clock: when it was made, and when and how fast each source answered."""
    sources = {
        name: {key: value for key, value in meta.items() if key not in ("fetched_at", "ms")}
        for name, meta in report.get("sources", {}).items()
    }
    return {**{key: value for key, value in report.items() if key != "generated_at"}, "sources": sources}


class EmptyValues(unittest.TestCase):
    """Garmin's ordinary empty values are no change of shape (review of 1.4.5): each report is the one that null gives."""

    def test_a_planned_workout_linked_to_nothing_is_not_linked(self):
        plain = weekly.build()
        for link in (0, "", "0"):
            with self.subTest(link=link):
                out = weekly_with(without_link(link))
                self.assertEqual((out["plan"], out["missing"]), (plain["plan"], plain["missing"]))

    def test_the_weekly_report_reads_an_empty_value_as_null(self):
        def at(path, value):
            def change(fx):
                node = fx
                for key in path[:-1]:
                    node = node[key]
                node[path[-1]] = value

            return change

        entry = ("schedule", "data", "workoutScheduleSummariesScalar")
        paths = [
            ("activities", 0, key)
            for key in ("activityId", "activityName", "activityType", "startTimeLocal", "duration", "distance")
        ]
        paths += [(*entry, 0, "isRestDay"), (*entry, 0, "workoutType"), entry]
        paths += [("sleep", "2026-03-05", "dailySleepDTO", key) for key in ("sleepTimeSeconds", "sleepScores")]
        for path in paths:
            with self.subTest(path=path):
                want = weekly_with(at(path, None))
                got = weekly_with(at(path, ""))
                self.assertEqual(timeless(got), timeless(want))

    def test_a_marker_of_nothing_is_not_the_primary_device(self):
        plain = weekly.build()

        def change(fx):
            for day in fx["training_status"].values():
                latest = day["mostRecentTrainingStatus"]["latestTrainingStatusData"]
                for record in latest.values():
                    if record.get("primaryTrainingDevice") is not True:
                        record["primaryTrainingDevice"] = 0
                latest["gone"] = ""

        self.assertEqual(weekly_with(change)["load"], plain["load"])

    def test_an_empty_answer_is_a_period_without_activities(self):
        class Empty(compare.FakeClient):
            """Garmin answers 204 for a period with nothing in it; garminconnect gives {} for that."""

            def connectapi(self, *args, **kwargs):
                return super().connectapi(*args, **kwargs) or {}

        want = compare.build(compare.FakeClient([]), "2026-03-02", "2026-03-08")
        got = compare.build(Empty([]), "2026-03-02", "2026-03-08")
        self.assertEqual(timeless(got), timeless(want))
        self.assertEqual((got["baseline"]["complete"], got["baseline"]["total"]["sessions"]), (True, 0))


class Compare(unittest.TestCase):
    def test_an_odd_distance_costs_its_totals_only(self):
        items = copy.deepcopy(compare.ACTIVITIES)
        items[5]["distance"] = [10500]
        client = compare.FakeClient(items)
        out = compare.build(client, "2026-03-02", "2026-03-08")
        run = out["period"]["by_sport"]["run"]
        self.assertEqual((run["sessions"], run["km"], run["pace_min_km"]), (2, None, None))
        self.assertIsNotNone(run["hours"])
        self.assertIsNone(out["change"]["by_sport"]["run"]["km"]["pct"])
        self.assertLessEqual({"period.by_sport.run.km", "period.total.km"}, set(out["missing"]))
        self.assertIsNone(out["period"]["activities"][0]["km"])

    def test_an_activity_of_an_unreadable_sport_leaves_the_period_without_totals(self):
        items = copy.deepcopy(compare.ACTIVITIES)
        items[5]["activityType"] = "running"
        out = compare.build(compare.FakeClient(items), "2026-03-02", "2026-03-08")
        self.assertFalse(out["period"]["complete"])
        self.assertTrue(out["baseline"]["complete"])
        self.assertIn("period", out["missing"])


class Analysis(unittest.TestCase):
    def reasons(self, name, change):
        data = analyze_support.fixture(name)
        change(data["responses"])
        with self.assertLogs("garmin_ext.analyze", "WARNING"):
            out, _ = analyze.run(name, client=analyze_support.FakeClient(data), fmt="detailed")
        return out, {m["field"]: m["reason"] for m in out["missing"]}

    def test_an_odd_lap_is_named_and_the_others_keep_their_numbers(self):
        plain, _ = analyze.run("run_intervals", fmt="detailed")
        out, reasons = self.reasons("run_intervals", lambda r: r["get_activity_splits"]["lapDTOs"].insert(0, 5))
        self.assertIn("lap 1:", reasons["laps"])
        self.assertEqual(out["activity"]["laps"], plain["activity"]["laps"] + 1)

    def test_an_odd_length_keeps_the_numbers_log_feedback_uses(self):
        def change(responses):
            lap = next(x for x in responses["get_activity_splits"]["lapDTOs"] if len(x.get("lengthDTOs") or []) > 2)
            lap["lengthDTOs"][1] = "gone"

        plain, _ = analyze.run("swim_pool", fmt="detailed")
        out, reasons = self.reasons("swim_pool", change)
        self.assertEqual([r["n"] for r in out["lengths"]], [r["n"] for r in plain["lengths"]])
        self.assertIn("could not be read", reasons["swim.lengths"])

    def test_an_empty_answer_is_a_day_without_activities(self):
        for raw in ({}, [], ""):
            missing = []
            block = aa.answer.context_block("2026-03-02", {"previous": raw}, missing, False)
            self.assertEqual(block["previous_day"], {"date": "2026-03-01", "activities": 0, "load": 0}, raw)
            self.assertNotIn("context.previous_day", [m["field"] for m in missing])
        for raw in (None, 5, {"items": []}, [5]):  # None: the call failed
            missing = []
            self.assertIsNone(aa.answer.context_block("2026-03-02", {"previous": raw}, missing, False)["previous_day"])
            self.assertIn("context.previous_day", [m["field"] for m in missing])

    def test_an_empty_text_in_a_lap_or_a_step_is_no_value(self):
        lap = {"distance": "", "averageHR": "", "intensityType": "", "lengthDTOs": ""}
        self.assertEqual(aa.laps.lap_gaps({"lapDTOs": [lap]}), [])
        self.assertFalse(aa.laps.type_unreadable({"activityType": "", "activityTypeDTO": {"typeKey": ""}}))
        self.assertFalse(aa.fetch._odd_steps([{"stepType": "", "endConditionValue": "", "workoutSteps": ""}]))
        self.assertTrue(aa.fetch._odd_steps([{"stepType": [], "endConditionValue": 5}]))

    def test_an_odd_step_type_leaves_no_workout(self):
        def change(responses):
            workout = next(iter(responses["get_workout_by_id"].values()))
            workout["workoutSegments"][0]["workoutSteps"][0]["stepType"] = "warmup"

        out, reasons = self.reasons("run_intervals", change)
        self.assertFalse(out["workout"]["linked"])
        self.assertIn("steps could not be read", reasons["workout"])


class Course(unittest.TestCase):
    POINTS = [{"distance": i * 50.0, "elevation": 100.0 + i} for i in range(60)]

    def test_a_normal_course_has_no_missing_key(self):
        self.assertNotIn("missing", course_profile.analyze_course({"courseId": 7, "geoPoints": self.POINTS}))

    def test_a_few_odd_points_are_left_out_and_counted(self):
        points = [*self.POINTS[:10], "gone", {"distance": 480.0, "elevation": [1]}, *self.POINTS[10:]]
        out = course_profile.analyze_course({"courseId": 7, "elevationGainMeter": "59", "geoPoints": points})
        self.assertIsNone(out["elevation_gain_m"])
        self.assertEqual(
            out["missing"],
            [
                "geo_points: 2 of 62 could not be read; the profile and climbs are without them",
                "elevation_gain_m",
            ],
        )
        json.dumps(out, allow_nan=False)

    def test_a_wholly_new_shape_stays_an_error(self):
        # not NoData: "no data" would hide that Garmin changed its answer
        for points in (5, {"a": 1}, [[0, 100], [50, 101]], [{"distance": {"m": i}, "elevation": 1} for i in range(9)]):
            with self.assertRaises(ValueError) as ctx:
                course_profile.analyze_course({"geoPoints": points})
            self.assertNotIsInstance(ctx.exception, sc.NoData)


if __name__ == "__main__":
    unittest.main()
