"""Tests for daily_status. Standard library only:

    cd ext && python3 -m unittest discover -s tests -t tests -p "test_daily_status*.py" -v

Fixtures in fixtures/daily_status/ are synthetic payloads in Garmin's raw
shapes. Tests that need upstream garmin_mcp (workout curation, selfcheck)
are skipped when it is not installed.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import time
import unittest
from unittest import mock

from test_daily_status_support import (
    ATHLETE as ATHLETE,
    DAY,
    EASY_ID as EASY_ID,
    FakeClient,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
    HAVE_UPSTREAM,
    HEBREW,
    NEEDS_UPSTREAM,
    NEXT,
    PREV,
    PREV2,
    PRE_SLEEP,
    PROFILE as PROFILE,
    RANGE_RIDE_ID as RANGE_RIDE_ID,
    RANGE_RUN_ID,
    RTL_RUN,
    SWIM_ID as SWIM_ID,
    THRESHOLD_ID as THRESHOLD_ID,
    TZ_NAME,
    WAKE,
    build,
    curated,
    default_data,
    entry,
    fixture,
    plan_client as plan_client,
    range_schedule,
    repeat as repeat,
    row,
    setUpModule as setUpModule,
    step,
    tearDownModule as tearDownModule,
    with_activity_ids,
)

import daily_status as ds
import status_common as sc

EMPTY_SUMMARY = (
    "Garmin Connect request failed: No data received from server. Garmin Connect may be "
    "unreachable; check your network connection or try again later."
)
INTERNAL_RE = re.compile(r"^internal error \(ref [0-9a-f]{8}\)$")


# A synthetic Garmin Coach workout uuid (canonical shape).
COACH_UUID = "c0ac0000-1111-2222-3333-444455556666"


# --- probe --------------------------------------------------------------------


class DayActivities(unittest.TestCase):
    """The activity search of one day reads further pages after a full one."""

    class Client:
        garmin_connect_activities = FakeClient.garmin_connect_activities

        def __init__(self, count, answer=None):
            self.count, self.answer, self.pages = count, answer, []

        def connectapi(self, path, params=None):
            start, limit = int(params["start"]), int(params["limit"])
            self.pages.append((start, limit))
            if self.answer is not None:
                return self.answer
            return [{"activityId": i} for i in range(self.count)][start : start + limit]

    def test_a_short_first_page_is_the_only_call(self):
        client = self.Client(3)
        self.assertEqual(len(ds._day_activities_call(client)("2026-03-07")), 3)
        self.assertEqual(client.pages, [(0, ds.ACTIVITY_PAGE)])

    def test_a_full_page_reads_the_next_one(self):
        client = self.Client(ds.ACTIVITY_PAGE + 5)
        got = ds._day_activities_call(client)("2026-03-07")
        self.assertEqual([a["activityId"] for a in got], list(range(ds.ACTIVITY_PAGE + 5)))
        self.assertEqual(client.pages, [(0, ds.ACTIVITY_PAGE), (ds.ACTIVITY_PAGE, ds.ACTIVITY_PAGE)])
        exact = self.Client(ds.ACTIVITY_PAGE)  # exactly one full page: one more (empty) page confirms the end
        self.assertEqual(len(ds._day_activities_call(exact)("2026-03-07")), ds.ACTIVITY_PAGE)
        self.assertEqual(len(exact.pages), 2)

    def test_the_pages_are_capped(self):
        client = self.Client(10 * ds.ACTIVITY_PAGE)
        got = ds._day_activities_call(client)("2026-03-07")
        self.assertEqual(len(got), ds.ACTIVITY_PAGE * ds.ACTIVITY_PAGES)
        self.assertEqual(len(client.pages), ds.ACTIVITY_PAGES)

    def test_an_answer_that_is_no_list_comes_back_as_is(self):
        self.assertEqual(ds._day_activities_call(self.Client(0, answer={}))("2026-03-07"), {})


class Probe(unittest.TestCase):
    def probe(self, sleep=None, ready=None):
        data = {
            f"sleep:{DAY}": sleep if sleep is not None else fixture("sleep_night"),
            f"readiness:{DAY}": ready if ready is not None else fixture("readiness"),
        }
        client = FakeClient(data)
        return build(client, probe=True), client

    def test_synced_night(self):
        out, client = self.probe()
        self.assertEqual(
            set(out),
            {"kind", "date", "generated_at", "tz", "sleep_synced", "sleep_end_local", "readiness_ready", "sources"},
        )
        self.assertEqual(
            (out["kind"], out["sleep_synced"], out["sleep_end_local"], out["readiness_ready"]),
            ("daily_probe", True, "05:52", True),
        )
        self.assertEqual(sorted(client.calls), [f"readiness:{DAY}", f"sleep:{DAY}"])

    def test_empty_shell_is_not_synced(self):
        out, _ = self.probe(sleep=fixture("sleep_shell"))
        self.assertEqual((out["sleep_synced"], out["sleep_end_local"]), (False, None))

    def test_other_calendar_date_is_not_synced(self):
        out, _ = self.probe(sleep=fixture("sleep_prev_night"))
        self.assertFalse(out["sleep_synced"])

    def test_readiness_without_score_is_not_ready(self):
        snap = fixture("readiness")
        snap[0]["score"] = None
        self.assertFalse(self.probe(ready=snap)[0]["readiness_ready"])
        self.assertFalse(self.probe(ready=[])[0]["readiness_ready"])

    def test_pre_sleep_row_alone_is_not_ready(self):
        self.assertFalse(self.probe(ready=[PRE_SLEEP])[0]["readiness_ready"])
        self.assertTrue(self.probe(ready=[PRE_SLEEP, WAKE])[0]["readiness_ready"])
        post = row("2026-03-18T07:00:00.0", ds.POST_EXERCISE_CONTEXT, score=55)
        self.assertTrue(self.probe(ready=[PRE_SLEEP, post])[0]["readiness_ready"])

    def test_probe_text(self):
        out = build(FakeClient({f"sleep:{DAY}": fixture("sleep_shell")}), probe=True, text_format="markdown")
        self.assertIn("Sleep: not synced from the watch yet", out["text"])
        synced, _ = self.probe()
        self.assertIn("05:52", ds.render_text(synced, "markdown"))


# --- end to end ---------------------------------------------------------------


class EndToEnd(unittest.TestCase):
    def test_full_report_from_fixtures(self):
        out = build()
        self.assertEqual(
            list(out),
            [
                "kind",
                "rules_version",
                "date",
                "weekday_en",
                "generated_at",
                "tz",
                "level",
                "level_en",
                "level_reason",
                "recommendation",
                "recommendation_en",
                "recovery",
                "load",
                "today",
                "today_done",
                "tomorrow",
                "flags",
                "in_range",
                "explain",
                "rules_checked",
                "missing",
                "thresholds",
                "thresholds_athlete",
                "thresholds_read",
                "sources",
            ],
        )
        self.assertEqual(
            (out["kind"], out["rules_version"], out["date"], out["weekday_en"]), ("daily_status", 5, DAY, "Wednesday")
        )
        self.assertEqual((out["generated_at"], out["tz"]), ("2026-03-18T06:30:00+02:00", TZ_NAME))
        rec = out["recovery"]
        self.assertEqual(
            list(rec),
            [
                "sleep_hours",
                "sleep_hhmm",
                "sleep_hours_prev",
                "sleep_score",
                "rem_min",
                "deep_min",
                "awake_min",
                "sleep_end_local",
                "hrv",
                "hrv_7d",
                "hrv_delta",
                "hrv_status",
                "hrv_range",
                "rhr",
                "rhr_7d",
                "rhr_delta",
                "readiness",
                "readiness_level",
                "readiness_at",
                "readiness_context",
                "readiness_latest",
                "recovery_hours",
                "recovery_hours_at",
                "body_battery",
                "body_battery_wake",
                "stress_avg",
                "spo2_avg",
                "spo2_min",
                "resp_sleep_avg",
            ],
        )
        self.assertEqual((rec["sleep_hours"], rec["sleep_hhmm"], rec["sleep_hours_prev"]), (6.25, "6:15", 5.7))
        self.assertEqual((rec["hrv"], rec["hrv_7d"], rec["hrv_delta"], rec["hrv_status"]), (58, 63, -5, "BALANCED"))
        self.assertEqual(rec["hrv_range"], {"low_upper": 49, "balanced_low": 55, "balanced_upper": 72})
        self.assertEqual((rec["rhr"], rec["rhr_7d"], rec["rhr_delta"]), (49, 46, 3))
        # 9.0 h at 05:58:41, report at 06:30.
        self.assertEqual((rec["readiness"], rec["readiness_level"], rec["recovery_hours"]), (52, "MODERATE", 8.5))
        self.assertEqual((rec["body_battery"], rec["body_battery_wake"], rec["stress_avg"]), (71, 64, 24))
        self.assertEqual(
            (rec["readiness_at"], rec["readiness_latest"], rec["recovery_hours_at"]), ("05:58", None, "05:58")
        )
        self.assertEqual(out["today_done"], [])  # nothing recorded yet today
        ld = out["load"]
        self.assertEqual(
            list(ld), ["acute", "chronic", "acwr", "acwr_status", "acwr_percent", "readiness_acute_load", "yesterday"]
        )
        self.assertEqual((ld["acwr"], ld["acwr_status"], ld["readiness_acute_load"]), (1.1, "OPTIMAL", 610))
        self.assertEqual([s["sport"] for s in ld["yesterday"]], ["other", "bike"])
        self.assertEqual((out["level"], out["level_en"], out["flags"]), ("green", "Green", []))
        self.assertEqual(out["recommendation"], "as_planned")
        self.assertEqual(out["thresholds"], ds.THRESHOLDS)
        self.assertEqual([w["name"] for w in out["today"]], ["Easy aerobic run"])
        self.assertEqual([w["name"] for w in out["tomorrow"]], ["Threshold intervals 5x6", "Technique swim"])
        self.assertTrue(all(src["ok"] for src in out["sources"].values()))
        self.assertIn("activities_today", out["sources"])
        # No range target in these workouts: no threshold fetched.
        self.assertEqual(out["thresholds_athlete"], {"lt_pace_min_km": None, "lt_hr": None, "ftp_w": None})
        self.assertFalse({"lactate_threshold", "cycling_ftp"} & set(out["sources"]))
        # 9c: nothing read, so the nulls are "not needed", never "Garmin has none"
        self.assertEqual(out["thresholds_read"], [])
        self.assertEqual([w["completed"] for w in out["today"]], [False])

    def test_schedule_query_covers_today_and_tomorrow(self):
        client = FakeClient()
        build(client)
        self.assertEqual(len(client.queries), 1)
        self.assertIn(f'startDate:"{DAY}", endDate:"{NEXT}"', client.queries[0]["query"])

    @unittest.skipUnless(HAVE_UPSTREAM, NEEDS_UPSTREAM)
    def test_workouts_classified_from_curated_details(self):
        client = FakeClient()
        out = build(client)
        today, tomorrow = out["today"], out["tomorrow"]
        self.assertEqual(
            today,
            [
                {
                    "name": "Easy aerobic run",
                    "sport": "run",
                    "km": 6.8,
                    "minutes": 48,
                    "class": "easy",
                    "hard": False,
                    "long": False,
                    "structured": True,
                    "reason": today[0]["reason"],
                    "completed": False,
                }
            ],
        )
        self.assertEqual((tomorrow[0]["class"], tomorrow[0]["hard"], tomorrow[0]["long"]), ("hard_or_long", True, True))
        self.assertIn("HR zone 4", tomorrow[0]["reason"])
        self.assertIn("hard work 1800 s", tomorrow[0]["reason"])  # 5 x 6 min
        self.assertEqual(
            (tomorrow[1]["sport"], tomorrow[1]["class"], tomorrow[1]["structured"]), ("swim", "easy", True)
        )
        # The swim has no duration estimate and its timed rests are not its duration.
        self.assertEqual((tomorrow[1]["minutes"], tomorrow[1]["km"]), (None, 2.0))
        self.assertEqual(out["missing"], [])
        self.assertEqual(
            sorted(k for k in out["sources"] if k.startswith("workout_")),
            ["workout_today_1", "workout_tomorrow_1", "workout_tomorrow_2"],
        )
        self.assertEqual(len(client.calls), 14)
        self.assertNotIn("lactate_threshold", client.calls)
        self.assertNotIn("cycling_ftp", client.calls)

    @unittest.skipUnless(HAVE_UPSTREAM, NEEDS_UPSTREAM)
    def test_thresholds_fetched_only_for_range_targets(self):
        data = default_data()
        data["schedule"] = range_schedule()
        client = FakeClient(data)
        out = build(client, include_sources=True)
        # Fetched after the workout steps were read.
        self.assertGreater(client.calls.index("lactate_threshold"), client.calls.index(f"workout:{RANGE_RUN_ID}"))
        self.assertIn("cycling_ftp", client.calls)
        self.assertEqual(out["thresholds_athlete"], {"lt_pace_min_km": "4:30", "lt_hr": 172, "ftp_w": 240})
        self.assertEqual(out["thresholds_read"], ["lt_pace_min_km", "lt_hr", "ftp_w"])
        run_, ride = out["today"][0], out["tomorrow"][0]
        self.assertEqual((run_["class"], run_["structured"]), ("easy", True))
        self.assertIn("pace range at 81% of threshold speed", run_["reason"])
        self.assertEqual((ride["class"], ride["hard"]), ("hard_or_long", True))
        self.assertIn("interval step power range at 98% of FTP", ride["reason"])
        self.assertTrue(out["sources"]["lactate_threshold"]["ok"] and out["sources"]["cycling_ftp"]["ok"])
        self.assertFalse([p for p in out["missing"] if p.startswith("thresholds_athlete")])
        # Debug keeps the thresholds but not the body weight.
        slim = out["debug"]["lactate_threshold"]["slim"]
        self.assertEqual(slim["speed_and_heart_rate"]["heartRate"], 172)
        self.assertNotIn("weight", json.dumps(slim))
        self.assertEqual(out["debug"]["cycling_ftp"]["slim"]["functionalThresholdPower"], 240)

    @unittest.skipUnless(HAVE_UPSTREAM, NEEDS_UPSTREAM)
    def test_threshold_failures_fall_back_and_are_missing(self):
        data = default_data()
        data["schedule"] = range_schedule()
        client = FakeClient(
            data,
            fail={
                "lactate_threshold": GarminConnectConnectionError(
                    "Garmin Connect request failed: API client error (404)"
                ),
                "cycling_ftp": RuntimeError("x"),
            },
        )
        out = build(client)
        run_, ride = out["today"][0], out["tomorrow"][0]
        self.assertFalse(run_["hard"])  # one step, not inside a repeat
        self.assertTrue(ride["hard"])  # power ranges inside a 4x repeat
        self.assertIn("inside a repeat (no threshold)", ride["reason"])
        self.assertEqual(out["thresholds_athlete"], {"lt_pace_min_km": None, "lt_hr": None, "ftp_w": None})
        self.assertIn("thresholds_athlete.lt_pace_min_km", out["missing"])
        self.assertIn("thresholds_athlete.ftp_w", out["missing"])
        self.assertNotIn("thresholds_athlete.lt_hr", out["missing"])  # no HR range planned
        # 9c: the needed ones were read and Garmin gave none (in missing); lt_hr was not needed, not listed
        self.assertEqual(out["thresholds_read"], ["lt_pace_min_km", "ftp_w"])
        self.assertFalse(out["sources"]["lactate_threshold"]["ok"])

    @unittest.skipUnless(HAVE_UPSTREAM, NEEDS_UPSTREAM)
    def test_threshold_fetch_within_report_deadline(self):
        data = default_data()
        data["schedule"] = range_schedule()
        client = FakeClient(data, slow={"lactate_threshold": 1.0})
        started = time.monotonic()
        with mock.patch("daily_status.report.DEADLINE_S", 0.4):
            out = build(client)
        self.assertLess(time.monotonic() - started, 5)
        self.assertFalse(out["sources"]["lactate_threshold"]["ok"])
        self.assertIn("thresholds_athlete.lt_pace_min_km", out["missing"])
        self.assertEqual(out["today"][0]["class"], "easy")

    def test_hebrew_name_with_digits_keeps_its_order(self):
        # Without isolates, a Hebrew name followed by "5x1000" inside "Today: ..."
        # shows the number on the wrong side.
        name = RTL_RUN + " 5x1000"
        data = default_data()
        data["schedule"] = {"data": {"workoutScheduleSummariesScalar": [entry(name, secs=3600)]}}
        out = build(FakeClient(data), text_format="markdown")
        self.assertIn("\u2068" + name + "\u2069 (", out["text"])
        self.assertEqual(out["today"][0]["name"], name)  # the JSON keeps the bare name

    def test_output_is_english_except_workout_names(self):
        # Workout names may be typed in Hebrew (or any script): they pass through as data,
        # every other string the tool produces is English, and no key is *_he.
        data = default_data()
        data["schedule"] = {
            "data": {
                "workoutScheduleSummariesScalar": [
                    entry(RTL_RUN + " hills", secs=3600),
                    entry(RTL_SWIM, "lap_swimming", secs=2400, date=NEXT),
                ]
            }
        }
        activities = fixture("activities_prev")
        activities[0]["activityName"] = RTL_RIDE
        data[f"activities:{PREV}"] = activities
        for fmt in ds.TEXT_FORMATS:
            with self.subTest(fmt=fmt):
                out = build(FakeClient(data), text_format=fmt, include_sources=True)
                names = [w["name"] for w in out["today"] + out["tomorrow"] + out["load"]["yesterday"] if w.get("name")]
                self.assertEqual(sum(1 for n in names if HEBREW.search(n)), 3)
                # The Hebrew name sits inside invisible direction isolates in the English line.
                self.assertIn("\u2068" + RTL_RUN + " hills\u2069", out["text"])
                found = []

                def walk(node, path):
                    if isinstance(node, dict):
                        for key, value in node.items():
                            self.assertFalse(str(key).endswith("_he"), path + [key])
                            walk(value, path + [key])
                    elif isinstance(node, list):
                        for i, value in enumerate(node):
                            walk(value, path + [i])
                    elif isinstance(node, str):
                        rest = node
                        for name in names:
                            rest = rest.replace(name, "")
                        # Any Hebrew word left over must come from a workout name.
                        words = re.findall("[\\u0590-\\u05FF]+", rest)
                        if any(not any(w in n for n in names) for w in words):
                            found.append((path, node))

                walk(out, [])
                self.assertEqual(found, [])
                for key in ("weekday_en", "level_en", "recommendation_en"):
                    self.assertIsInstance(out[key], str)

    def test_workout_done_today(self):
        data = default_data()
        data[f"activities:{DAY}"] = with_activity_ids(fixture("activities_today"))
        out = build(FakeClient(data), text_format="markdown")
        self.assertEqual([w["completed"] for w in out["today"]], [True])
        self.assertEqual([w["completed"] for w in out["tomorrow"]], [False, False])
        self.assertEqual(
            (out["recommendation"], out["recommendation_en"]), ("done_today", "Today's workout is already done.")
        )
        self.assertIn(", done)", out["text"])
        self.assertNotIn("8880001", json.dumps(out))

    def test_all_of_todays_workouts_done_plural(self):
        data = default_data()
        data["schedule"] = {
            "data": {"workoutScheduleSummariesScalar": [entry("Run", secs=1800), entry("Ride", "cycling", secs=3600)]}
        }
        ride = fixture("activities_prev")[0]  # a virtual ride
        ride["startTimeLocal"] = f"{DAY} 05:50:00"
        data[f"activities:{DAY}"] = with_activity_ids(fixture("activities_today") + [ride])
        out = build(FakeClient(data))
        self.assertEqual(
            (out["recommendation"], out["recommendation_en"]), ("done_today", "Today's workouts are already done.")
        )
        # Only the run done: the ride still decides the day.
        data[f"activities:{DAY}"] = with_activity_ids(fixture("activities_today"))
        out = build(FakeClient(data))
        self.assertEqual([w["completed"] for w in out["today"]], [True, False])
        self.assertNotEqual(out["recommendation"], "done_today")

    def test_hard_workout_done_clears_recovery_incomplete(self):
        data = default_data()
        # Recovery 8.5 h left; a tempo run (hard by name) planned today.
        data["schedule"] = {"data": {"workoutScheduleSummariesScalar": [entry("Tempo run", secs=2400)]}}
        before = build(FakeClient(copy.deepcopy(data)))
        self.assertEqual([f["id"] for f in before["flags"]], ["recovery_incomplete"])
        self.assertEqual(before["recommendation"], "as_planned_may_stop")
        data[f"activities:{DAY}"] = with_activity_ids(fixture("activities_today"))
        after = build(FakeClient(data))
        self.assertEqual((after["flags"], after["level"], after["recommendation"]), ([], "green", "done_today"))

    def test_readiness_from_the_primary_training_device(self):
        data = default_data()
        latest = data[f"training_status:{DAY}"]["mostRecentTrainingStatus"]["latestTrainingStatusData"]
        latest["990001"] = latest.pop("device-a")  # marked primaryTrainingDevice in the fixture
        row = data[f"readiness:{DAY}"][0]
        row["deviceId"] = 990001
        newer = dict(
            row,
            deviceId=990002,
            score=81,
            level="HIGH",
            timestamp="2026-03-18T04:20:00.0",
            timestampLocal="2026-03-18T06:20:00.0",
        )
        data[f"readiness:{DAY}"] = [newer, row]
        out = build(FakeClient(data), include_sources=True, text_format="markdown")
        self.assertEqual((out["recovery"]["readiness"], out["recovery"]["readiness_level"]), (52, "MODERATE"))
        self.assertNotIn("99000", json.dumps(out))

    def test_empty_daily_summary_is_not_systemic(self):
        # Upstream's proxy words an empty day like a network failure; the rest must still load.
        client = FakeClient(fail={f"stats:{DAY}": GarminConnectConnectionError(EMPTY_SUMMARY)})
        out = build(client)
        self.assertGreater(len(client.calls), 1)
        self.assertFalse(out["sources"]["stats"]["ok"])
        self.assertEqual(out["sources"]["stats"]["error"], "no data from Garmin")
        self.assertTrue(all(src["ok"] for name, src in out["sources"].items() if name != "stats"))
        self.assertEqual((out["recovery"]["sleep_hours"], out["recovery"]["readiness"]), (6.25, 52))
        self.assertIsNone(out["recovery"]["rhr"])
        self.assertIn("recovery.rhr", out["missing"])
        self.assertNotEqual(out["level"], "incomplete")
        self.assertEqual([w["name"] for w in out["today"]], ["Easy aerobic run"])

    @unittest.skipIf(HAVE_UPSTREAM, "covers the plain-python path")
    def test_without_upstream_workouts_are_unstructured_guesses(self):
        out = build()
        self.assertEqual(out["missing"], ["today[0].structured", "tomorrow[0].structured", "tomorrow[1].structured"])
        self.assertTrue(out["tomorrow"][0]["long"])

    def test_failing_source_is_missing_not_fatal(self):
        out = build(FakeClient(fail={f"stats:{DAY}": ValueError("boom")}))
        rec = out["recovery"]
        self.assertEqual((rec["rhr"], rec["rhr_7d"], rec["rhr_delta"], rec["body_battery"]), (None, None, None, None))
        self.assertIn("recovery.rhr", out["missing"])
        self.assertIn("recovery.rhr_7d", out["missing"])
        self.assertFalse(out["sources"]["stats"]["ok"])
        # A ValueError is not a Garmin error: internal, with a ref for the log line and no exception text.
        self.assertRegex(out["sources"]["stats"]["error"], INTERNAL_RE)
        self.assertNotIn("boom", json.dumps(out["sources"]))
        # Not a systemic error: the rest still ran.
        self.assertTrue(out["sources"]["sleep"]["ok"])
        self.assertEqual(rec["sleep_hours"], 6.25)

    def test_failing_hrv_keeps_overnight_value_from_sleep(self):
        out = build(FakeClient(fail={f"hrv:{DAY}": RuntimeError("no hrv")}))
        rec = out["recovery"]
        self.assertEqual((rec["hrv"], rec["hrv_7d"], rec["hrv_range"]), (58, None, None))
        self.assertIn("recovery.hrv_7d", out["missing"])
        self.assertIn("recovery.hrv_range", out["missing"])
        self.assertFalse(out["sources"]["hrv"]["ok"])

    def test_systemic_first_failure_skips_the_rest(self):
        # A systemic first failure is an error, not an all-missing status; no other call is made.
        rate_limited = GarminConnectTooManyRequestsError("Garmin rate limit hit: 429. Wait a few minutes")
        client = FakeClient(fail={f"stats:{DAY}": rate_limited})
        with self.assertRaises(sc.SystemicFailure) as ctx:
            build(client)
        self.assertEqual(str(ctx.exception), "Garmin rate limit")
        self.assertEqual(client.calls, [f"stats:{DAY}"])

    def test_slow_source_times_out(self):
        client = FakeClient(slow={f"training_status:{DAY}": 1.0})
        with mock.patch("daily_status.report.CALL_TIMEOUT_S", 0.3):
            out = build(client)
        self.assertFalse(out["sources"]["training_status"]["ok"])
        self.assertIn("timeout", out["sources"]["training_status"]["error"])
        self.assertIsNone(out["load"]["acwr"])
        self.assertIn("load.acwr", out["missing"])
        self.assertTrue(out["sources"]["sleep"]["ok"])

    def test_slow_source_cut_by_report_deadline(self):
        client = FakeClient(slow={f"training_status:{DAY}": 1.0})
        started = time.monotonic()
        with mock.patch("daily_status.report.DEADLINE_S", 0.4):
            out = build(client)
        self.assertFalse(out["sources"]["training_status"]["ok"])
        self.assertIn("timeout", out["sources"]["training_status"]["error"])
        self.assertIsNone(out["load"]["acwr_status"])
        self.assertTrue(out["sources"]["stats"]["ok"])
        self.assertLess(time.monotonic() - started, 5)

    @unittest.skipUnless(HAVE_UPSTREAM, NEEDS_UPSTREAM)
    def test_deadline_spent_skips_workout_details(self):
        client = FakeClient(slow={f"hrv:{PREV2}": 0.8})
        with mock.patch("daily_status.report.DEADLINE_S", 0.5):
            out = build(client)
        self.assertFalse(out["sources"]["hrv_d2"]["ok"])
        detail = out["sources"]["workout_today_1"]
        self.assertFalse(detail["ok"])
        self.assertIn("deadline", detail["error"])
        self.assertIsNone(out["today"][0]["structured"])
        self.assertTrue(out["today"][0]["reason"].startswith("workout details unavailable"))
        self.assertIn("today[0].structured", out["missing"])
        self.assertIn("hrv_trend.d-2", out["missing"])

    def test_graphql_error_means_unknown_calendar(self):
        data = default_data()
        data["schedule"] = {"data": None, "errors": [{"message": "boom"}]}
        with self.assertLogs("garmin_ext.status", level="DEBUG") as logs:
            out = build(FakeClient(data))
        self.assertEqual((out["today"], out["tomorrow"]), (None, None))
        self.assertFalse(out["sources"]["schedule"]["ok"])
        self.assertIn("today", out["missing"])
        self.assertIn("tomorrow", out["missing"])
        # A source phrase (an error on Garmin's side), and one log line like any other failed source.
        self.assertEqual(out["sources"]["schedule"]["error"], "Garmin Connect did not answer")
        self.assertEqual(
            [(r.levelno, r.getMessage()) for r in logs.records if "source=schedule " in r.getMessage()],
            [(logging.WARNING, "status source failed: source=schedule group=unavailable: GraphQL answer without data")],
        )
        self.assertNotIn("boom", json.dumps(out))

    def test_rest_day_is_no_planned_workout(self):
        data = default_data()
        data["schedule"] = {"data": {"workoutScheduleSummariesScalar": [entry("Rest", isRestDay=True)]}}
        out = build(FakeClient(data))
        self.assertEqual((out["today"], out["recommendation"]), ([], "no_planned_workout"))

    @unittest.skipUnless(HAVE_UPSTREAM, NEEDS_UPSTREAM)
    def test_coach_workout_by_uuid(self):
        data = default_data()
        data["schedule"] = {
            "data": {"workoutScheduleSummariesScalar": [entry("Coach tempo", secs=2400, workoutUuid=COACH_UUID)]}
        }
        data[f"workout:{COACH_UUID}"] = fixture("workout_threshold_run")
        client = FakeClient(data)
        out = build(client)
        self.assertIn(f"workout:{COACH_UUID}", client.calls)
        self.assertEqual((out["today"][0]["hard"], out["today"][0]["structured"]), (True, True))

    @unittest.skipUnless(HAVE_UPSTREAM, NEEDS_UPSTREAM)
    def test_coach_workout_bad_uuid_is_never_called(self):
        # The uuid goes into the URL path: any other shape is no uuid (no call), never an error.
        for bad in (
            "x/../../userprofile-service",
            "abc?x",
            COACH_UUID + "\n",
            " " + COACH_UUID,
            COACH_UUID.replace("-", ""),
            42,
        ):
            with self.subTest(bad=bad):
                data = default_data()
                data["schedule"] = {
                    "data": {"workoutScheduleSummariesScalar": [entry("Coach tempo", secs=2400, workoutUuid=bad)]}
                }
                client = FakeClient(data)
                out = build(client, include_sources=True, text_format="markdown")
                self.assertEqual([c for c in client.calls if str(c).startswith("workout:")], [])
                self.assertEqual(out["today"][0]["name"], "Coach tempo")
                self.assertFalse(out["today"][0]["structured"])
                self.assertIn("text", out)
                self.assertNotIn("userprofile-service", json.dumps(out))
                self.assertNotIn("abc?x", json.dumps(out))

    def test_workout_call_needs_a_canonical_uuid(self):
        client = FakeClient()
        self.assertIsNone(ds._workout_call(client, {"workoutUuid": "x/../../userprofile-service"}))
        self.assertIsNone(ds._workout_call(client, {"workoutUuid": COACH_UUID + "\n"}))
        fn, args, _ = ds._workout_call(client, {"workoutUuid": COACH_UUID})
        self.assertEqual(args, (f"workout-service/fbt-adaptive/{COACH_UUID}",))

    def test_workout_call_needs_a_positive_ascii_id(self):
        # "²".isdigit() is True but int("²") raises: one such entry must not fail the whole report.
        client = FakeClient()
        for bad in ("²", "0", 0, -3, True, "12 ", "1/2"):
            with self.subTest(bad=bad):
                self.assertIsNone(ds._workout_call(client, {"workoutId": bad}))
        for good, want in (("123", 123), (123, 123)):
            fn, args, _ = ds._workout_call(client, {"workoutId": good})
            self.assertEqual(args, (want,))

    def test_flags_level_and_recommendation_end_to_end(self):
        data = default_data()
        data[f"sleep:{DAY}"]["dailySleepDTO"]["sleepTimeSeconds"] = 18000  # 5:00
        data[f"readiness:{DAY}"][0]["score"] = 35
        data[f"stats:{DAY}"]["restingHeartRate"] = 53  # 7-day 46
        out = build(FakeClient(data))
        self.assertEqual([f["id"] for f in out["flags"]], ["high_rhr", "sleep_debt", "low_readiness"])
        self.assertEqual((out["level"], out["recommendation"]), ("red", "shorten"))

    def test_odd_payload_shapes_never_raise(self):
        odd_values = [
            "text",
            7,
            [],
            [1, "x"],
            {"dailySleepDTO": []},
            {"hrvSummary": "x"},
            {"mostRecentTrainingStatus": {"latestTrainingStatusData": [1]}},
            {"data": "x"},
        ]
        keys = [k for k in default_data() if not k.startswith("workout:")]
        for odd in odd_values:
            with self.subTest(odd=odd):
                data = default_data()
                for key in keys:
                    data[key] = copy.deepcopy(odd)
                out = build(FakeClient(data), include_sources=True, text_format="markdown")
                self.assertEqual(out["recovery"]["sleep_hours"], None)
                self.assertIn("recovery.sleep_hours", out["missing"])
                self.assertIn("text", out)
        weird = curated(step("interval", target={"workoutTargetTypeKey": "pace.zone"}, zone=5), "not a step")
        weird["segments"].append("not a segment")
        self.assertEqual(ds.classify_workout(entry(secs=600), weird)["class"], "easy")

    def test_bad_arguments_raise_value_error(self):
        for kw in (
            {"date": "2026-02-30"},
            {"date": "tomorrow"},
            {"text_format": "html"},
            {"text_format": "telegram"},
            {"tz": "Mars/Base"},
        ):
            with self.subTest(**kw), self.assertRaises(ValueError):
                build(**kw)


RTL_SWIM = "\u05e9\u05d7\u05d9\u05d9\u05d4"
RTL_RIDE = "\u05e8\u05db\u05d9\u05d1\u05d4"


if __name__ == "__main__":
    unittest.main()
