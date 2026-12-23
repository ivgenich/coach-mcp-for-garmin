"""Tests for launch.py: the description notes and the answer additions for upstream's tools (tool_answers.py,
re-exported by launch.py).

    cd ext && python -m unittest discover -s tests -t tests -p test_launch_answers.py

Shared helpers: test_launch_support.py.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import unittest
from unittest import mock

import daily_status
import mcp2_compat
import server_instructions
import tool_answers
import tool_errors

from test_launch_support import (
    answers,
    call_tools,
    ERAS,
    EXT,
    FakeServer,
    HAVE_UPSTREAM,
    load_launch,
    quiet,
    RATE_TEXT,
    Stubs,
)


class NotStored(unittest.TestCase):
    """1.4.6: a failed call of log_feedback or log_checkin says that nothing was stored, and gives the doctor sentence
    when the call reports a red flag. The real server's answers: launch's fixed login text drops what a tool adds."""

    LOGIN = "Error: Garmin login missing or expired: no session"
    DATABASE = "No data: the plan database did not answer; try again in a few minutes."
    SHARP = {"pain": 6, "pain_location": "knee", "sharp": True}

    def answer(self, text, arguments, name="log_checkin"):
        from mcp_types import CallToolResult, TextContent

        failed = text.startswith("Error")
        given = CallToolResult(
            content=[TextContent(type="text", text=text)], structured_content={"result": text}, is_error=failed
        )
        out = tool_answers.not_stored(name, arguments, given)
        self.assertEqual(out.structured_content, {"result": out.content[0].text})
        self.assertEqual(out.is_error, failed)
        self.assertEqual(given.content[0].text, text)  # a copy: the tool's own result is not changed
        return out.content[0].text

    @unittest.skipUnless(HAVE_UPSTREAM, "needs mcp 2.x")
    def test_what_is_added(self):
        nothing = " " + tool_answers.NOT_STORED
        sharp = " " + daily_status.RED_FLAG_STORED
        rest = " " + daily_status.RED_FLAG_STORED_SYMPTOMS
        said = "No data: the database did not answer; nothing was stored."
        internal = "Error: Internal server error (ref 0123abcd)."
        cases = (
            (self.LOGIN, {"feel": 3}, nothing),
            (self.LOGIN, self.SHARP, nothing + sharp),
            (self.LOGIN, {"symptoms": "chest_fever_aches"}, nothing + rest),
            (self.DATABASE, {"rpe": 6, **self.SHARP}, nothing + sharp),
            (said, {"feel": 3}, ""),
            (said, self.SHARP, sharp),
            (said + sharp, self.SHARP, ""),  # plan_tools' TEXT_NO_OPEN_SESSION_SHARP
            (internal, self.SHARP, sharp),  # it may have failed after the write
            ("Error: Invalid input: sharp must be true or false.", {"sharp": "x"}, ""),  # corrected and sent again
            ("Error: Invalid input: workout_key is not a session of the plan.", self.SHARP, nothing + sharp),
            ('{"stored":true}', self.SHARP, ""),
            (self.LOGIN, {"clear_all": True}, ""),
            (self.LOGIN, {"date": "2026-12-08", "clear": True}, ""),
        )
        for text, arguments, added in cases:
            with self.subTest(text=text[:40], arguments=arguments):
                self.assertEqual(self.answer(text, arguments), text + added)
        self.assertEqual(self.answer(self.LOGIN, self.SHARP, name="get_daily_status"), self.LOGIN)

    @unittest.skipUnless(HAVE_UPSTREAM, "needs mcp 2.x")
    def test_every_result_shape_passes(self):
        for odd in (None, object(), mock.Mock(content=[])):
            self.assertIs(tool_answers.not_stored("log_checkin", self.SHARP, odd), odd)


@unittest.skipUnless(HAVE_UPSTREAM, "needs mcp 2.x")
class RefusedBeforeTheTool(unittest.TestCase):
    """1.4.6: launch.py refuses pain 11, "5" or an unlisted place before log_feedback runs; with sharp pain in the call
    the tool still marks the day and gives the doctor sentence. The real service behind launch.py's server."""

    DAY = "2026-12-01"
    SHARP = {"rpe": 5, "pain": 5, "pain_location": "shin", "sharp": True}

    def setUp(self):
        import plan_tools
        import test_red_flag_days as cases
        from types import SimpleNamespace

        from mcp.server.fastmcp import FastMCP

        self.case = case = cases.Notes("test_the_next_day_is_a_new_date")
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.addCleanup(tool_answers.REFUSED_LOG.clear)
        import checkin
        import checkin_tools

        self.addCleanup(checkin.configure, None)
        launch = load_launch(self, Stubs().modules)
        real = mock.patch.dict(sys.modules, {"daily_status": daily_status})  # checkin_tools imports it when called
        real.start()
        self.addCleanup(real.stop)
        self.server = launch.read_only_server_class(FastMCP, {"log_feedback", "log_checkin"})("test")

        def adder(fn, name, description):
            if name in ("log_feedback", "log_checkin"):
                self.server.add_tool(fn, name=name, description=description)

        cfg = SimpleNamespace(plan_tracking=True, plan_writes=False, activity_feedback=False)
        plan_tools.register(adder, cfg, lambda: None, store=case.store, today=lambda: case.today)
        client = case.check._get_client
        checkin_tools.register(adder, cfg, client, store=case.checkins, today=lambda: case.today)

    def call(self, tool="log_feedback", **arguments):
        case = self.case
        for mark in case.marks():
            del case.store.meta[mark]
        quiet(self)
        (result,) = call_tools(self.server, "legacy", [(tool, arguments)])
        self.assertTrue(result.is_error)
        self.assertEqual(case.checkins.checkins(case.fp, case.today, case.today), [])
        self.assertEqual(case.store.day_feedback(case.fp, case.today, case.today), [])
        return result.content[0].text

    def test_sharp_pain_beside_a_bad_value_is_marked(self):
        for bad in (
            {"pain": 11},
            {"pain": "5"},
            {"pain": 5.5},
            {"pain": True},
            {"pain_location": "thigh"},
            {"rpe": 11},
        ):
            for form in ({"date": self.DAY}, {"workout_key": "20261202-run"}):
                with self.subTest(bad=bad, form=form):
                    self.case.refused(self.call(**form, **{**self.SHARP, **bad}))
        self.case.refused(self.call(date=self.DAY, **{**self.SHARP, "pain_location": " Shin "}))  # never stored
        for values in (self.SHARP, {"pain": 11, "sharp": "true"}, {**self.SHARP, "pain": 11}):  # sharp as a text
            self.case.refused(self.call(date=self.DAY, **{**values, "sharp": "true"}))

    def test_a_check_in_value_of_the_wrong_type_is_marked(self):
        sharp = {"pain_location": "shin", "sharp": True}
        for values in ({**sharp, "pain": 5.5}, {**sharp, "pain": True}, {"pain": 5.5, "sharp": "true"}):
            with self.subTest(values=values):
                self.case.refused(self.call("log_checkin", **values))
        rest = {"symptoms": "chest_fever_aches"}
        self.case.refused(self.call("log_checkin", feel=2.5, **rest), held=("symptoms",))
        self.case.refused(self.call("log_checkin", pain=True, **sharp, **rest), held=("pain", "symptoms"))

    def test_an_unclear_value_makes_no_mark(self):
        for sharp in (False, "false", "maybe", "yes!", "", None, 1, 1.0, 7, []):
            for tool in ("log_feedback", "log_checkin"):
                with self.subTest(sharp=sharp, tool=tool):
                    text = self.call(tool, date=self.DAY, **{**self.SHARP, "pain": 5.5, "sharp": sharp})
                    if sharp != 1:  # the sentence may come once too often, a mark may not
                        self.assertNotIn(daily_status.RED_FLAG_REFERRAL_EN, text)
                    self.assertEqual(self.case.marks(), [])
        # symptoms are no argument of log_feedback: they do not make its sharp true
        self.call(date=self.DAY, **{**self.SHARP, "pain": 11, "sharp": False}, symptoms="chest_fever_aches")
        self.assertEqual(self.case.marks(), [])
        for odd in ({"date": "2026-11-01"}, {"date": self.DAY, "clear": True}, {"pain": 0.0}):
            self.call("log_checkin", **{"pain": 5.5, "pain_location": "shin", "sharp": True, "feel": 2.5, **odd})
            self.assertEqual(self.case.marks(), [])

    def test_no_mark_with_a_bad_date_or_session_or_without_sharp(self):
        for form in ({"date": "2026-11-01"}, {"date": "x"}, {"workout_key": "20270101-run"}, {"workout_key": "x"}):
            with self.subTest(form=form):
                text = self.call(**form, **{**self.SHARP, "pain": 11})
                self.assertEqual(text.count(daily_status.RED_FLAG_REFERRAL_EN), 1)
                self.assertIn("Nothing was stored.", text)
                self.assertEqual(self.case.marks(), [])
        dull = self.call(date=self.DAY, **{**self.SHARP, "pain": 11, "sharp": False})
        self.assertEqual(dull, tool_errors.bad_input_text("pain must be a whole number from 0 to 10"))
        self.assertEqual(self.case.marks(), [])

    def test_a_tool_that_fails_leaves_the_refusal(self):
        def broken(arguments, detail):
            raise RuntimeError("SECRET")

        tool_answers.REFUSED_LOG["log_feedback"] = broken
        with self.assertLogs("garmin_ext.plans", "WARNING") as logs:
            text = self.call(date=self.DAY, **{**self.SHARP, "pain": 11})
        self.assertIn(daily_status.RED_FLAG_REFERRAL_EN, text)
        self.assertNotIn("SECRET", text + "".join(logs.output))


class DescriptionNoteAtRegistration(unittest.TestCase):
    """add_tool() ends the description of each tool in TOOL_NOTES with its note
    and of each tool in FREE_TEXT_TOOLS with the data note (after the tool's
    own), and passes every other description through untouched."""

    def test_only_free_text_tools_get_the_note(self):
        class Recorder(FakeServer):
            def add_tool(self, fn, name=None, **kwargs):
                self.added.append((name or fn.__name__, kwargs.get("description")))

        def get_activities():
            """List activities.

            Args:
                limit: How many.
            """

        def get_stats():
            """Daily stats."""

        launch = load_launch(self, Stubs().modules)
        server = launch.read_only_server_class(
            Recorder, {"get_activities", "get_stats", "get_courses", "get_vo2max_trend"}
        )()
        note = "\n\n" + server_instructions.FREE_TEXT_NOTE
        server.tool()(get_activities)  # the docstring, as the SDK would use it
        server.tool()(get_stats)  # not a free-text tool
        server.tool(name="get_courses", description="Saved courses.  \n")(get_stats)  # an explicit description
        server.tool(name="get_vo2max_trend")(get_stats)  # a tool note only
        # The docstring loses its indentation, so the noted descriptions stay under 2,048 characters.
        self.assertEqual(
            server.added,
            [
                (
                    "get_activities",
                    "List activities.\n\nArgs:\n    limit: How many.\n\n" + launch.TOOL_NOTES["get_activities"] + note,
                ),
                ("get_stats", None),
                ("get_courses", "Saved courses." + note),
                ("get_vo2max_trend", "Daily stats.\n\n" + launch.TOOL_NOTES["get_vo2max_trend"]),
            ],
        )
        self.assertIn("band for acute load", launch.TOOL_NOTES["get_training_status"])
        self.assertIn("band for acute load", launch.TOOL_NOTES["get_training_load_trend"])
        for name, text in launch.TOOL_NOTES.items():
            with self.subTest(tool=name):
                text.encode("ascii")
                self.assertLessEqual(len(text), 300)


def upstream_training_answer(tool, client, **arguments):
    from garmin_mcp import training

    return upstream_answer(training, tool, client, **arguments)


def upstream_answer(module, tool, client, **arguments):
    """The text the tool `tool` of upstream's `module` answers with `client` as its Garmin client: the exact shape
    the additions see (the function is called directly, no server)."""
    tools = {}

    class App:
        def tool(self, *args, **kwargs):
            def register(fn):
                tools[fn.__name__] = fn
                return fn

            return register

    with mock.patch.object(module, "garmin_client", client):
        module.register_tools(App())
        return asyncio.run(tools[tool](**arguments))


# Made-up fitnessstats rows in the units Garmin answers them (centimeters, milliseconds, calories x 4.19).
PROGRESS_ROWS = {
    "distance": {
        "running": {"count": 5, "sum": 3104354.0, "avg": 620870.8, "min": 402200.0, "max": 1003954.0},
        "cycling": {"count": 1, "sum": 2210000.0, "avg": 2210000.0, "min": 2210000.0, "max": 2210000.0},
    },
    "duration": {"running": {"count": 5, "sum": 10748244.0, "avg": 2149648.8, "min": 1400000.0, "max": 3900244.0}},
    "elevationGain": {"running": {"count": 5, "sum": 129300.0, "avg": 25860.0, "min": 0.0, "max": 51300.0}},
    "calories": {
        "running": {
            "count": 5,
            "sum": 2104.0113 * 4.19,
            "avg": 420.80226 * 4.19,
            "min": 300.4 * 4.19,
            "max": 700.6 * 4.19,
        }
    },
}
LOAD_DTO = {
    "dailyTrainingLoadAcute": 612.0,
    "dailyTrainingLoadChronic": 455.0,
    "dailyAcuteChronicWorkloadRatio": 1.3,
    "acwrStatus": "OPTIMAL",
    "acwrPercent": 62,
    "minTrainingLoadChronic": 364.0,
    "maxTrainingLoadChronic": 682.5,
}


class TrainingClient:
    """The garminconnect calls upstream's progress and training tools make, in the shapes Garmin answers."""

    def get_progress_summary_between_dates(self, start, end, metric):
        stats = {sport: {metric: row} for sport, row in PROGRESS_ROWS[metric].items()}
        return [{"date": end, "countOfActivities": 9, "stats": stats}]

    def get_devices(self):
        return [{"deviceId": 3400000001, "primaryDevice": True, "displayName": "Sample Watch"}]

    def get_training_status(self, date):
        return {
            "mostRecentTrainingStatus": {
                "latestTrainingStatusData": {
                    "3400000001": {
                        "deviceId": 3400000001,
                        "calendarDate": date,
                        "trainingStatus": 4,
                        "sport": "RUNNING",
                        "trainingStatusFeedbackPhrase": "PRODUCTIVE_1",
                        "fitnessTrend": 2,
                        "primaryTrainingDevice": True,
                        "acuteTrainingLoadDTO": dict(LOAD_DTO),
                    }
                }
            },
            "mostRecentVO2Max": {"generic": {"vo2MaxValue": 53.0, "vo2MaxPreciseValue": 53.4}},
        }

    def __init__(self, power_sport="RUNNING"):
        self.power_sport = power_sport

    def get_lactate_threshold(self, latest=True, start_date=None, end_date=None):
        if not latest:
            return {
                "speed": [{"from": start_date, "value": 0.4, "series": "running"}],
                "power": [{"from": start_date, "value": 345, "series": "running"}],
            }
        return {
            "speed_and_heart_rate": {
                "speed": 0.40277665,
                "heartRate": 159,
                "heartRateCycling": 157,
                "calendarDate": "2026-10-23T07:56:13.523",
            },
            "power": {
                "functionalThresholdPower": 345,
                "weight": 62.0,
                "powerToWeight": 5.56,
                "sport": self.power_sport,
                "calendarDate": "2026-10-23T07:46:58.0",
                "isStale": False,
            },
        }


@unittest.skipUnless(HAVE_UPSTREAM, "needs mcp 2.x and upstream garmin_mcp")
class AnswerAdditions(unittest.TestCase):
    """add_to_answer() over upstream's own answers: fields added, none removed or renamed, the dump style kept,
    and anything unexpected left as it was."""

    def setUp(self):
        self.launch = load_launch(self, Stubs().modules)

    def progress(self, metric):
        return upstream_training_answer(
            "get_progress_summary_between_dates",
            TrainingClient(),
            start_date="2026-11-01",
            end_date="2026-11-23",
            metric=metric,
        )

    def assert_only_added(self, before, after):
        if isinstance(before, dict):
            for key, value in before.items():
                self.assertIn(key, after)
                self.assertTrue(isinstance(value, (dict, list)) or after[key] == value, key)
                self.assert_only_added(value, after[key])
        elif isinstance(before, list):
            self.assertEqual(len(before), len(after))
            for old, new in zip(before, after):
                self.assert_only_added(old, new)

    def test_progress_summary_gets_its_unit_and_converted_copies(self):
        add = self.launch.add_to_answer
        expected = {
            "distance": ("cm", {"sum_m": 31043.5, "avg_m": 6208.7, "min_m": 4022.0, "max_m": 10039.5}),
            "duration": ("ms", {"sum_s": 10748.2, "avg_s": 2149.6, "min_s": 1400.0, "max_s": 3900.2}),
            "elevationGain": ("cm", {"sum_m": 1293.0, "avg_m": 258.6, "min_m": 0.0, "max_m": 513.0}),
            "calories": ("kcal", {"sum_rounded": 2104, "avg_rounded": 421, "min_rounded": 300, "max_rounded": 701}),
        }
        for metric, (unit, copies) in expected.items():
            with self.subTest(metric=metric):
                raw = self.progress(metric)
                text = add("get_progress_summary_between_dates", raw)
                before, after = json.loads(raw), json.loads(text)
                self.assert_only_added(before, after)
                self.assertEqual(after["unit"], unit)
                self.assertEqual(list(after)[:2], ["metric", "unit"])
                running = after["stats_by_activity_type"]["running"]
                self.assertEqual({k: running[k] for k in copies}, copies)
                self.assertEqual(list(running)[-4:], list(copies))
                self.assertEqual(text, json.dumps(after, indent=2))  # upstream's indent=2, ensure_ascii
        cycling = json.loads(add("get_progress_summary_between_dates", self.progress("distance")))
        self.assertEqual(cycling["stats_by_activity_type"]["cycling"]["sum_m"], 22100.0)

    def test_training_status_and_load_trend_get_the_acute_band(self):
        add = self.launch.add_to_answer
        raw = upstream_training_answer("get_training_status", TrainingClient(), date="2026-11-23")
        after = json.loads(add("get_training_status", raw))
        self.assert_only_added(json.loads(raw), after)
        self.assertEqual((after["optimal_acute_load_min"], after["optimal_acute_load_max"]), (364.0, 682.5))
        keys = list(after)
        at = keys.index("optimal_chronic_load_max")
        self.assertEqual(keys[at + 1 : at + 3], ["optimal_acute_load_min", "optimal_acute_load_max"])

        raw = upstream_training_answer(
            "get_training_load_trend", TrainingClient(), start_date="2026-11-21", end_date="2026-11-23"
        )
        text = add("get_training_load_trend", raw)
        after = json.loads(text)
        self.assert_only_added(json.loads(raw), after)
        self.assertEqual(len(after["trend"]), 3)
        for entry in after["trend"]:
            self.assertEqual((entry["optimal_acute_load_min"], entry["optimal_acute_load_max"]), (364.0, 682.5))
        self.assertEqual(text, json.dumps(after, indent=2))

    def test_a_running_threshold_power_is_named_as_running_power(self):
        add = self.launch.add_to_answer
        raw = upstream_training_answer("get_lactate_threshold", TrainingClient())
        text = add("get_lactate_threshold", raw)
        after = json.loads(text)
        self.assert_only_added(json.loads(raw), after)
        self.assertEqual((after["sport"], after["running_threshold_power_watts"]), ("RUNNING", 345))
        keys = list(after)
        self.assertEqual(keys[keys.index("functional_threshold_power_watts") + 1], "running_threshold_power_watts")
        self.assertEqual(text, json.dumps(after, indent=2))
        # A cycling record is an FTP, and the history answer names no sport: both stay as upstream wrote them.
        for raw in (
            upstream_training_answer("get_lactate_threshold", TrainingClient(power_sport="CYCLING")),
            upstream_training_answer(
                "get_lactate_threshold", TrainingClient(), start_date="2026-10-01", end_date="2026-10-31"
            ),
        ):
            with self.subTest(raw=raw[:40]):
                self.assertIs(add("get_lactate_threshold", raw), raw)
        self.assertIn("running_threshold_power_watts", self.launch.TOOL_NOTES["get_lactate_threshold"])

    def test_personal_records_get_their_right_names(self):
        from garmin_mcp import challenges

        def record(type_id, value):
            return {"typeId": type_id, "value": value, "prStartTimeLocalFormatted": "2026-05-02T07:00:00.0"}

        rows = {
            5: (6000.0, "Fastest Half Marathon", "1:40:00"),
            10: (210.6, "Best 20-Minute Power Cycling", "211 W"),
            17: (2000.0, "Longest Pool Swim", "2.00 km"),
            18: (100.9, "Fastest 100m Pool Swim", "1:40"),
            19: (95.0, "Pool Swim Record (typeId=19)", "1:35"),
            20: (480.9, "Fastest 400m Pool Swim", "8:00"),
            21: (610.0, "Pool Swim Record (typeId=21)", "10:10"),
            22: (930.0, "Fastest 750m Pool Swim", "15:30"),
            23: (1260.5, "Fastest 1000m Pool Swim", "21:00"),
            25: (3605.2, "Fastest 1500m Pool Swim", "1:00:05"),
        }
        client = mock.Mock()
        client.get_personal_record.return_value = [record(n, row[0]) for n, row in rows.items()]
        raw = upstream_answer(challenges, "get_personal_record", client)
        text = self.launch.add_to_answer("get_personal_record", raw)
        before, after = json.loads(raw), json.loads(text)
        self.assertEqual({r["type_id"]: (r["raw_value"], r["record_type"], r["value"]) for r in after}, rows)
        self.assertEqual({r["type_id"] for r in after if "note" in r}, {19, 21, 22})
        self.assertEqual([r["date"] for r in after], [r["date"] for r in before])
        self.assertEqual(text, json.dumps(after, indent=2))
        # Every wrong name is still the one upstream gives: if this fails, upstream changed its list, so check the table.
        names = {r["type_id"]: r["record_type"] for r in before}
        for type_id, (wrong, *_) in tool_answers.RECORD_NAMES.items():
            self.assertEqual(names[type_id], wrong)

    def test_a_record_upstream_names_right_or_oddly_stays_as_it_is(self):
        for records in (
            [{"record_type": "Fastest 400m Pool Swim", "type_id": 20, "value": "8:00", "raw_value": 480.9}],
            [{"record_type": "Fastest 500m Pool Swim", "type_id": 20, "value": None, "raw_value": None}],
            [{"record_type": "Fastest 500m Pool Swim", "type_id": "20", "raw_value": 480.9}],
            [{"record_type": "Fastest 500m Pool Swim", "type_id": [20], "raw_value": 480.9}],
            [{"record_type": "Fastest 5K", "type_id": 3, "value": "22:00", "raw_value": 1320.0}, 7, None],
            [],
            {"records": []},
        ):
            with self.subTest(records=records):
                text = json.dumps(records)
                self.assertIs(self.launch.add_to_answer("get_personal_record", text), text)

    def test_present_fields_are_never_doubled_or_overwritten(self):
        add = self.launch.add_to_answer
        fixed = json.dumps(
            {
                "metric": "distance",
                "unit": "m",
                "stats_by_activity_type": {
                    "running": {"count": 1, "sum": 31043.5, "avg": 31043.5, "min": 31043.5, "max": 31043.5}
                },
            },
            indent=2,
        )
        self.assertIs(add("get_progress_summary_between_dates", fixed), fixed)  # an upstream fix: left alone
        status = json.dumps(
            {
                "optimal_chronic_load_min": 364.0,
                "optimal_chronic_load_max": 682.5,
                "optimal_acute_load_min": 1.0,
                "optimal_acute_load_max": 2.0,
            }
        )
        self.assertIs(add("get_training_status", status), status)
        partly = json.dumps(
            {"optimal_chronic_load_min": 364.0, "optimal_chronic_load_max": 682.5, "optimal_acute_load_min": 1.0}
        )
        self.assertEqual(json.loads(add("get_training_status", partly))["optimal_acute_load_min"], 1.0)
        self.assertEqual(json.loads(add("get_training_status", partly))["optimal_acute_load_max"], 682.5)
        compact = json.dumps({"optimal_chronic_load_min": 3.0}, separators=(",", ":"))
        self.assertEqual(
            add("get_training_status", compact), '{"optimal_chronic_load_min":3.0,"optimal_acute_load_min":3.0}'
        )

    def test_unexpected_shapes_and_other_tools_come_back_unchanged(self):
        add = self.launch.add_to_answer
        cases = [
            ("get_progress_summary_between_dates", text)
            for text in (
                "No progress summary found for distance between 2026-11-01 and 2026-11-23.",
                "[1, 2]",
                "{not json",
                json.dumps({"metric": "steps", "stats_by_activity_type": {}}),
                json.dumps({"metric": "distance", "stats_by_activity_type": []}),
                json.dumps({"metric": "distance", "stats_by_activity_type": {"running": 5}}),
                json.dumps({"metric": "distance", "stats_by_activity_type": {"running": {"sum": "x"}}}),
            )
        ]
        cases += [
            ("get_lactate_threshold", json.dumps({"sport": "RUNNING", "functional_threshold_power_watts": "x"})),
            (
                "get_lactate_threshold",
                json.dumps(
                    {"sport": "RUNNING", "functional_threshold_power_watts": 345, "running_threshold_power_watts": 340}
                ),
            ),
            ("get_lactate_threshold", json.dumps({"sport": None, "functional_threshold_power_watts": 345})),
            ("get_training_status", json.dumps({"acute_load": 612.0})),
            ("get_training_load_trend", json.dumps({"trend": "none"})),
            ("get_training_load_trend", json.dumps({"trend": [{"atl": 1.0}, 7]})),
            ("get_activity", json.dumps({"optimal_chronic_load_min": 3.0})),
            ("get_training_status", None),
        ]
        for name, text in cases:
            with self.subTest(text=text):
                self.assertIs(add(name, text), text)
        with mock.patch.dict(self.launch.ANSWER_ADDITIONS, {"get_activity": mock.Mock(side_effect=RuntimeError)}):
            self.assertEqual(add("get_activity", "{}"), "{}")

    def test_through_the_override_text_and_structured_result_agree(self):
        FastMCP = mcp2_compat.install().FastMCP
        names = ("get_progress_summary_between_dates", "get_training_status")
        server = self.launch.read_only_server_class(FastMCP, set(names))("test")
        server.tool(name=names[0], structured_output=True)(answers)
        server.tool(name=names[1], structured_output=False)(answers)
        quiet(self, "mcp", "garmin_ext")
        raw = self.progress("distance")
        status = upstream_training_answer("get_training_status", TrainingClient(), date="2026-11-23")
        for mode in ERAS:
            progress, training, failed = call_tools(
                server, mode, [(names[0], {"text": raw}), (names[1], {"text": status}), (names[1], {"text": RATE_TEXT})]
            )
            with self.subTest(mode=mode):
                (text,) = [block.text for block in progress.content]
                self.assertEqual(text, self.launch.add_to_answer(names[0], raw))
                self.assertNotEqual(text, raw)
                self.assertEqual(progress.structured_content, {"result": text})
                (text,) = [block.text for block in training.content]
                self.assertIn('"optimal_acute_load_max": 682.5', text)
                self.assertIsNone(training.structured_content)
                self.assertEqual(
                    [block.text for block in failed.content], [tool_errors.client_text(tool_errors.RATE_LIMITED)]
                )


class OwnToolsInTheReadme(unittest.TestCase):
    """ext/README.md counts and names the tools whose answers the wrapper leaves uncleaned (launch.OWN_TOOLS): it said
    3 while the code left 15 alone (scan F1-04). Standard library only."""

    def test_the_count_and_the_names_match_own_tools(self):
        launch = load_launch(self, Stubs().modules)
        with open(os.path.join(EXT, "README.md"), encoding="utf-8") as f:
            readme = f.read()
        start = readme.index("- The wrapper leaves the answers of this repository's ")
        bullet = readme[start : readme.index("\n- Every other tool", start)]
        count = int(re.match(r"- The wrapper leaves the answers of this repository's (\d+) own tools", bullet).group(1))
        self.assertEqual(count, len(launch.OWN_TOOLS))
        named = set(re.findall(r"`([a-z_]+)`", bullet.split("):", 1)[1].split(".", 1)[0]))
        self.assertEqual(named, set(launch.OWN_TOOLS))
        with open(os.path.join(EXT, "launch.py"), encoding="utf-8") as f:
            self.assertNotRegex(f.read(), r"(?i)\b(3|three) tools\b")


@unittest.skipUnless(HAVE_UPSTREAM, "needs upstream garmin_mcp")
class Vo2maxSport(unittest.TestCase):
    """What TOOL_NOTES and docs/tools.md say of get_vo2max_trend, on upstream's own code (upstream #487)."""

    def ask(self, days, **arguments):
        from garmin_mcp import training

        garmin = mock.Mock()
        tools = {}

        class App:
            def tool(self, *_, **__):
                return lambda fn: tools.setdefault(fn.__name__, fn)

        with (
            mock.patch.object(training, "garmin_client", garmin),
            mock.patch.object(training, "_get_max_metrics_range", return_value=(True, days)),
        ):
            training.register_tools(App())
            garmin.get_training_status.return_value = {}
            text = asyncio.run(tools["get_vo2max_trend"](start_date="2026-11-01", end_date="2026-11-03", **arguments))
        return json.loads(text)

    def test_running_wins_by_default_and_sport_picks_another(self):
        cycling = [{"cycling": {"calendarDate": f"2026-11-0{d}", "vo2MaxPreciseValue": 50.0 + d}} for d in (1, 2, 3)]
        running = [{"generic": {"calendarDate": "2026-11-02", "vo2MaxPreciseValue": 47.5}}]
        got = self.ask(cycling + running)
        self.assertEqual((got["sport"], got["latest_vo2_max"]), ("running", 47.5))
        got = self.ask(cycling)
        self.assertEqual((got["sport"], got["latest_vo2_max"]), ("cycling", 53.0))
        got = self.ask(cycling + running, sport="cycling")
        self.assertEqual((got["sport"], got["latest_vo2_max"]), ("cycling", 53.0))
        got = self.ask(cycling + running, sport="both")
        latest = {name: series["latest_vo2_max"] for name, series in got["sports"].items()}
        self.assertEqual(latest, {"running": 47.5, "cycling": 53.0})


if __name__ == "__main__":
    unittest.main()
