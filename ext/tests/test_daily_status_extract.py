"""Tests for daily_status: what the report reads from Garmin's answers (sleep, readiness, load, the day's sessions)."""

from __future__ import annotations

import copy
import datetime as dt
import unittest
from zoneinfo import ZoneInfo

from test_daily_status_support import (
    DAY,
    FakeClient,
    HAVE_UPSTREAM,
    NEXT,
    NOW,
    PREV,
    PRE_SLEEP,
    TZ,
    TZ_NAME,
    WAKE,
    build,
    curated,
    default_data,
    entry,
    fixture,
    row,
    run,
    setUpModule as setUpModule,
    snapshot,
    step,
    tearDownModule as tearDownModule,
)

import daily_status as ds
import status_common as sc
import weekly_status as ws


def readiness(payload, now=NOW, is_today=True):
    return ds.extract_readiness(payload, DAY, zone=TZ, now=now, is_today=is_today)


class RecoveryHours(unittest.TestCase):
    def test_reached_zero_is_zero(self):
        out = readiness([snapshot("2026-03-18T05:58:41.0", 900, phrase="REACHED_ZERO")])
        self.assertEqual(out["recovery_hours"], 0.0)

    def test_reached_zero_after_exercise_is_the_new_recovery(self):
        # Wake-up row with a minute left; the workout then resets the clock.
        # Garmin marks the post-exercise row REACHED_ZERO (the old clock ran
        # out) while its recoveryTime is the new clock: 690 min = 11.5 h.
        wake = dict(
            snapshot("2026-03-18T05:00:00.0", 1, score=60, phrase="NO_CHANGE_SLEEP"), inputContext=ds.WAKEUP_CONTEXT
        )
        post = dict(
            snapshot("2026-03-18T06:50:00.0", 690, score=48, phrase="REACHED_ZERO"),
            inputContext=ds.POST_EXERCISE_CONTEXT,
        )
        now = dt.datetime(2026, 3, 18, 7, 30, tzinfo=TZ)  # 40 min after the workout row
        today = readiness([wake, post], now=now)
        self.assertEqual((today["readiness"], today["recovery_hours"]), (60, 10.8))
        self.assertEqual(readiness([wake, post], is_today=False)["recovery_hours"], 11.5)
        # REACHED_ZERO on any other row still reads as 0 (upstream's meaning).
        wake_zero = dict(snapshot("2026-03-18T05:00:00.0", 690, phrase="REACHED_ZERO"), inputContext=ds.WAKEUP_CONTEXT)
        self.assertEqual(readiness([wake_zero], is_today=False)["recovery_hours"], 0.0)

    def test_elapsed_time_subtracted_for_today(self):
        # Snapshot 05:58:41 local, 9 h left; three hours later 6 h are left.
        # Reading the naive timestamp as UTC would be two hours off.
        now = dt.datetime(2026, 3, 18, 8, 58, 41, tzinfo=TZ)
        self.assertEqual(readiness([snapshot("2026-03-18T05:58:41.0", 540)], now=now)["recovery_hours"], 6.0)

    def test_elapsed_time_across_a_dst_change_counts_real_hours(self):
        """A row with only the watch's wall clock, read in the report's zone: the elapsed time is real hours,
        also across the night the clocks go forward (scan V2-N03)."""
        berlin, day = ZoneInfo("Europe/Berlin"), "2027-03-28"  # 02:00 becomes 03:00 that night
        local_only = snapshot("2027-03-28T01:30:00.0", 600, date=day)
        with_gmt = dict(local_only, timestamp="2027-03-28T00:30:00.0")
        now = dt.datetime(2027, 3, 28, 3, 30, tzinfo=berlin)  # one real hour after the row
        for snap in (local_only, with_gmt):
            with self.subTest(gmt="timestamp" in snap):
                out = ds.extract_readiness([snap], day, zone=berlin, now=now, is_today=True)
                self.assertEqual(out["recovery_hours"], 9.0)

    def test_naive_now_is_read_in_the_report_zone(self):
        out = run(ds.build_daily_status(FakeClient(), DAY, tz=TZ_NAME, now=dt.datetime(2026, 3, 18, 8, 58, 41)))
        self.assertEqual(out["recovery"]["recovery_hours"], 6.0)

    def test_no_subtraction_for_another_day_and_floor_zero(self):
        snap = [snapshot("2026-03-18T05:58:41.0", 540)]
        self.assertEqual(readiness(snap, is_today=False)["recovery_hours"], 9.0)
        late = dt.datetime(2026, 3, 18, 20, 0, tzinfo=TZ)
        self.assertEqual(readiness(snap, now=late)["recovery_hours"], 0.0)

    def test_newest_snapshot_wins(self):
        snaps = [snapshot("2026-03-18T05:58:41.0", 540, score=52), snapshot("2026-03-18T10:20:00.0", 900, score=44)]
        now = dt.datetime(2026, 3, 18, 10, 20, tzinfo=TZ)
        out = readiness(snaps, now=now)
        self.assertEqual((out["readiness"], out["recovery_hours"]), (44, 15.0))

    def test_elapsed_time_from_the_gmt_timestamp(self):
        # A watch on another clock (here nine hours ahead of GMT): timestampLocal read in the
        # report's zone would be seven hours off; the GMT timestamp is not.
        snap = snapshot("2026-03-18T12:58:41.0", 540)
        snap["timestamp"] = "2026-03-18T03:58:41.0"  # 05:58:41 in the report's zone
        now = dt.datetime(2026, 3, 18, 8, 58, 41, tzinfo=TZ)
        self.assertEqual(readiness([snap], now=now)["recovery_hours"], 6.0)
        self.assertEqual(ds.snapshot_time(snap, TZ), dt.datetime(2026, 3, 18, 3, 58, 41, tzinfo=dt.timezone.utc))
        # Epoch milliseconds work too; without a GMT value the local one is read in the zone.
        snap["timestamp"] = 1773806321000
        self.assertEqual(readiness([snap], now=now)["recovery_hours"], 6.0)
        del snap["timestamp"]
        self.assertEqual(ds.snapshot_time(snap, TZ), dt.datetime(2026, 3, 18, 12, 58, 41, tzinfo=TZ))
        self.assertIsNone(ds.snapshot_time({"timestamp": "x", "timestampLocal": None}, TZ))
        # Newest first goes by GMT as well.
        early = dict(snapshot("2026-03-18T23:00:00.0", 600, score=61), timestamp="2026-03-18T02:00:00.0")
        late = dict(snapshot("2026-03-18T06:00:00.0", 300, score=47), timestamp="2026-03-18T04:00:00.0")
        self.assertEqual(readiness([early, late], is_today=False)["readiness"], 47)

    def test_rows_of_the_primary_training_device_win(self):
        watch = dict(snapshot("2026-03-18T05:58:41.0", 540, score=52), deviceId=990001)
        other = dict(snapshot("2026-03-18T09:30:00.0", 120, score=77), deviceId=990002)

        def pick(rows, device_id):
            return ds.extract_readiness(rows, DAY, zone=TZ, now=NOW, is_today=False, device_id=device_id)["readiness"]

        self.assertEqual(pick([watch, other], "990001"), 52)  # not the newest row, but the primary's
        self.assertEqual(pick([watch, other], "990002"), 77)
        self.assertEqual(pick([watch, other], None), 77)  # primary unknown: newest row
        self.assertEqual(pick([watch, other], "990003"), 77)  # primary has no rows that day
        plain = [snapshot("2026-03-18T05:58:41.0", 540, score=52), snapshot("2026-03-18T09:30:00.0", 120, score=77)]
        self.assertEqual(pick(plain, "990001"), 77)  # rows carry no device id
        records = {
            "990002": {"acuteTrainingLoadDTO": {}},
            "990001": {"primaryTrainingDevice": True, "deviceId": 990001, "acuteTrainingLoadDTO": {}},
        }
        payload = {"mostRecentTrainingStatus": {"latestTrainingStatusData": records}}
        self.assertEqual(ds.primary_device_id(payload), "990001")
        del records["990001"]["deviceId"]
        self.assertEqual(ds.primary_device_id(payload), "990001")  # the map key is the device id
        del records["990001"]["primaryTrainingDevice"]
        self.assertIsNone(ds.primary_device_id(payload))  # no device marked primary
        self.assertIsNone(ds.primary_device_id("x"))

    def test_snapshots_of_other_days_or_without_score_ignored(self):
        self.assertEqual(readiness([snapshot("2026-03-17T06:00:00.0", 540, date=PREV)])["readiness"], None)
        self.assertEqual(readiness([snapshot("2026-03-18T06:00:00.0", 540, score=None)])["readiness"], None)
        self.assertEqual(readiness({})["recovery_hours"], None)

    def test_fixture_values(self):
        out = readiness(fixture("readiness"), is_today=False)
        self.assertEqual(
            out,
            {
                "readiness": 52,
                "readiness_level": "MODERATE",
                "readiness_at": "05:58",
                "readiness_context": "wake_up",
                "readiness_latest": None,
                "recovery_hours": 9.0,
                "recovery_hours_at": "05:58",
                "acute_load": 610,
            },
        )

    def test_fixture_is_a_wake_up_row(self):
        self.assertEqual(fixture("readiness")[0]["inputContext"], ds.WAKEUP_CONTEXT)

    @unittest.skipUnless(HAVE_UPSTREAM, "needs upstream garmin_mcp")
    def test_fallback_matches_upstream(self):
        from garmin_mcp.health_wellness import _hours_from_recovery_minutes as upstream

        for args in ((90, None), (0, None), (-5, None), (None, None), (True, None), (899, "REACHED_ZERO"), (61, "X")):
            self.assertEqual(ds._hours_from_minutes_fallback(*args), upstream(*args), args)


class MorningReadiness(unittest.TestCase):
    """readiness = the morning picture; the recovery clock = the newest row."""

    def test_pre_sleep_row_alone_is_no_readiness_yet(self):
        out = readiness([PRE_SLEEP], is_today=False)
        self.assertEqual((out["readiness"], out["readiness_level"]), (None, None))
        self.assertEqual(out["recovery_hours"], 0.0)  # the clock still comes from the newest row
        self.assertIsNone(ds.morning_snapshot([PRE_SLEEP]))

    def test_wake_up_row_gives_the_score(self):
        out = readiness([PRE_SLEEP, WAKE], is_today=False)
        self.assertEqual((out["readiness"], out["readiness_level"], out["recovery_hours"]), (63, "MODERATE", 4.0))

    def test_later_post_exercise_row_keeps_the_morning_score(self):
        post = row("2026-03-18T09:40:00.0", ds.POST_EXERCISE_CONTEXT, minutes=900, score=38)
        post["acuteLoad"] = 720
        now = dt.datetime(2026, 3, 18, 10, 40, tzinfo=TZ)
        out = readiness([post, WAKE, PRE_SLEEP], now=now)
        self.assertEqual((out["readiness"], out["readiness_level"]), (63, "MODERATE"))  # wake-up row
        self.assertEqual((out["recovery_hours"], out["acute_load"]), (14.0, 720))  # newest row

    def test_post_exercise_rows_only_use_the_newest(self):
        early = row("2026-03-18T07:00:00.0", ds.POST_EXERCISE_CONTEXT, minutes=600, score=55)
        late = row("2026-03-18T11:00:00.0", ds.POST_EXERCISE_CONTEXT, minutes=480, score=47)
        out = readiness([early, late, PRE_SLEEP], is_today=False)
        self.assertEqual((out["readiness"], out["recovery_hours"]), (47, 8.0))
        # No wake-up row: the score is a post-workout one, and the answer says so.
        self.assertEqual(out["readiness_context"], "post_exercise")

    def test_readiness_context_is_named_in_the_text(self):
        data = default_data()
        data[f"readiness:{DAY}"] = [row("2026-03-18T11:00:00.0", ds.POST_EXERCISE_CONTEXT, minutes=480, score=47)]
        out = build(FakeClient(data))
        self.assertEqual(out["recovery"]["readiness_context"], "post_exercise")
        self.assertIn("- Readiness after a workout: 47", ds.render_text(out))
        self.assertEqual(readiness([WAKE], is_today=False)["readiness_context"], "wake_up")

    def test_scored_realtime_row_counts_before_the_wake_up_row(self):
        scored = row("2026-03-18T05:20:00.0", ds.REALTIME_CONTEXT, score=57)
        self.assertEqual(readiness([PRE_SLEEP, scored], is_today=False)["readiness"], 57)
        # Once the wake-up row exists, a later realtime row does not replace it.
        evening = row("2026-03-18T21:00:00.0", ds.REALTIME_CONTEXT, score=35)
        self.assertEqual(readiness([evening, WAKE, scored], is_today=False)["readiness"], 63)

    def test_full_status_before_sync_is_incomplete(self):
        data = default_data()
        data[f"sleep:{DAY}"] = fixture("sleep_shell")
        data[f"readiness:{DAY}"] = [PRE_SLEEP]
        out = build(FakeClient(data))
        self.assertIsNone(out["recovery"]["readiness"])
        self.assertIn("recovery.readiness", out["missing"])
        self.assertEqual(out["level"], "incomplete")
        data[f"readiness:{DAY}"] = [PRE_SLEEP, WAKE]
        self.assertEqual(build(FakeClient(data))["recovery"]["readiness"], 63)


class Sleep(unittest.TestCase):
    def test_fixture_night(self):
        out = ds.extract_sleep(fixture("sleep_night"), DAY, TZ)
        self.assertEqual(out["sleep_hours"], 6.25)
        self.assertEqual(out["sleep_hhmm"], "6:15")
        self.assertEqual((out["sleep_score"], out["rem_min"], out["deep_min"], out["awake_min"]), (74, 80, 70, 26))
        self.assertEqual(out["sleep_end_local"], "05:52")
        self.assertEqual((out["spo2_avg"], out["spo2_min"], out["resp_sleep_avg"]), (95, 88, 13.6))

    def test_end_time_from_gmt_when_local_missing(self):
        data = fixture("sleep_night")
        del data["dailySleepDTO"]["sleepEndTimestampLocal"]
        self.assertEqual(ds.extract_sleep(data, DAY, TZ)["sleep_end_local"], "05:52")

    def test_shell_and_other_night_are_not_this_night(self):
        self.assertIsNone(ds.night(fixture("sleep_shell"), DAY))
        self.assertIsNone(ds.night(fixture("sleep_prev_night"), DAY))
        self.assertTrue(all(v is None for v in ds.extract_sleep(fixture("sleep_shell"), DAY, TZ).values()))

    def test_one_digit_fraction_timestamp(self):
        self.assertEqual(sc.parse_garmin_time("2026-03-18T05:58:41.0"), dt.datetime(2026, 3, 18, 5, 58, 41))
        self.assertIsNone(sc.parse_garmin_time("not a time"))


class OtherExtraction(unittest.TestCase):
    def test_sessions_none_empty_and_sorted(self):
        self.assertIsNone(ds.extract_sessions(None))
        self.assertEqual(ds.extract_sessions({}), [])
        sessions = ds.extract_sessions(fixture("activities_prev"))
        self.assertEqual([s["type"] for s in sessions], ["strength_training", "virtual_ride"])
        ride = sessions[1]
        self.assertEqual(
            (
                ride["sport"],
                ride["minutes"],
                ride["km"],
                ride["avg_hr"],
                ride["max_hr"],
                ride["load"],
                ride["aerobic_te"],
                ride["anaerobic_te"],
            ),
            ("bike", 67, 33.6, 128, 151, 92, 3.0, 0.7),
        )

    def test_athlete_thresholds_from_payloads(self):
        athlete = ds.athlete_thresholds(fixture("lactate_threshold"), fixture("cycling_ftp"))
        self.assertAlmostEqual(athlete["lt_speed_mps"], 3.7)  # raw 0.37 cm/ms
        self.assertEqual((athlete["lt_hr"], athlete["ftp_w"]), (172, 240))
        self.assertEqual(ds.athlete_out(athlete), {"lt_pace_min_km": "4:30", "lt_hr": 172, "ftp_w": 240})
        self.assertEqual(ds.athlete_thresholds(None, [fixture("cycling_ftp")])["ftp_w"], 240)
        self.assertEqual(ds.athlete_thresholds("x", 7), {"lt_speed_mps": None, "lt_hr": None, "ftp_w": None})
        self.assertEqual(ds.athlete_out(None), {"lt_pace_min_km": None, "lt_hr": None, "ftp_w": None})
        # A value already in m/s (x10 = 37 m/s) means the unit changed: unknown, not misjudged.
        changed = {"speed_and_heart_rate": {"speed": 3.7, "heartRate": 172}}
        self.assertIsNone(ds.athlete_thresholds(changed, None)["lt_speed_mps"])
        self.assertEqual(ds.pace_min_km(4.0), "4:10")
        self.assertIsNone(ds.pace_min_km(0))

    @unittest.skipUnless(HAVE_UPSTREAM, "needs upstream garmin_mcp")
    def test_lt_speed_fallback_matches_upstream(self):
        from garmin_mcp.training import _lactate_threshold_speed_mps as upstream

        for raw in (0.37, 0.4, 0.29):
            self.assertAlmostEqual(ds._lt_speed_fallback(raw), upstream(raw))
        for raw in (None, 0):
            self.assertEqual(ds._lt_speed_fallback(raw), upstream(raw))

    def test_completion_matching(self):
        today_runs = fixture("activities_today")  # one run, no ids
        run = ds.classify_workout(entry("Run"), None)
        ride = ds.classify_workout(entry("Ride", "cycling"), None)
        cases = [
            # (workouts as (entry, classified), activities, expected)
            ([(entry("Run"), run)], today_runs, [True]),
            ([(entry("Ride", "cycling"), ride)], today_runs, [False]),  # other sport
            ([(entry("Run"), run), (entry("Run 2"), dict(run))], today_runs, [True, False]),  # one each
            ([(entry("Run", associatedActivityId=5), run)], [], [True]),  # linked by Garmin
            ([(entry("Run"), run)], [], [False]),
        ]
        for pairs, payload, expected in cases:
            with self.subTest(expected=expected):
                workouts = [copy.deepcopy(w) for _, w in pairs]
                ds.mark_completed(workouts, [e for e, _ in pairs], ds.completion_activities(copy.deepcopy(payload)))
                self.assertEqual([w["completed"] for w in workouts], expected)
        # A linked activity is not used again for another workout.
        linked = [entry("Run", associatedActivityId=5), entry("Run 2")]
        workouts = [dict(run), dict(run)]
        ds.mark_completed(workouts, linked, [{"date": DAY, "sport": "run", "id": 5}])
        self.assertEqual([w["completed"] for w in workouts], [True, False])
        # Activities without ids still pair one to one; another date does not count.
        two = fixture("activities_today") * 2
        acts = ds.completion_activities(two)
        self.assertEqual([a["id"] for a in acts], ["#0", "#1"])
        workouts = [dict(run), dict(run)]
        ds.mark_completed(workouts, [entry("Run"), entry("Run 2")], acts)
        self.assertEqual([w["completed"] for w in workouts], [True, True])
        workouts = [dict(run)]
        ds.mark_completed(workouts, [entry("Run", date=NEXT)], acts)
        self.assertEqual(workouts[0]["completed"], False)
        self.assertEqual(ds.completion_activities({}), [])

    def test_other_sports_complete_by_their_own_type(self):
        def done(workout_type, activity_type):
            planned_entry = entry("Session", workout_type)
            workouts = [ds.classify_workout(planned_entry, None)]
            acts = ds.completion_activities(
                [
                    {
                        "startTimeLocal": f"{DAY} 07:00:00",
                        "activityId": 8880009,
                        "activityType": {"typeKey": activity_type},
                    }
                ]
            )
            ds.mark_completed(workouts, [planned_entry], acts)
            return workouts[0]["completed"]

        self.assertFalse(done("strength_training", "walking"))  # both "other", different things
        self.assertTrue(done("strength_training", "strength_training"))
        self.assertTrue(done("Strength_Training", "strength_training"))
        self.assertFalse(done("yoga", "pilates"))
        # run / bike / swim still pair by sport group.
        self.assertTrue(done("running", "treadmill_running"))
        self.assertTrue(done("cycling", "virtual_ride"))
        self.assertTrue(done("swimming", "open_water_swimming"))
        self.assertFalse(done("running", "walking"))
        self.assertEqual(sc.completion_sport(None), "other")
        self.assertEqual(sc.completion_sport("lap_swimming"), "swim")

    def test_gmt_only_activity_falls_on_the_queried_day(self):
        # No startTimeLocal: the list was asked for DAY, so the activity is DAY's even when its GMT time read in
        # the report zone is the next day (23:30 GMT = 01:30 in Athens). It completes DAY's workout.
        late = {"startTimeGMT": f"{DAY} 23:30:00", "activityId": 8880010, "activityType": {"typeKey": "running"}}
        acts = ds.completion_activities([late], TZ, dt.date.fromisoformat(DAY))
        want = {"date": DAY, "sport": "run", "id": 8880010, "seconds": None, "meters": None}
        self.assertEqual(acts, [want])
        workouts = [ds.classify_workout(entry("Run"), None)]
        ds.mark_completed(workouts, [entry("Run")], acts)
        self.assertTrue(workouts[0]["completed"])
        # Without the queried day the GMT time is read in the zone; startTimeLocal always wins.
        self.assertEqual(ds.completion_activities([late], TZ)[0]["date"], NEXT)
        local = dict(late, startTimeLocal=f"{DAY} 22:00:00")
        self.assertEqual(ds.completion_activities([local], TZ, dt.date.fromisoformat(NEXT))[0]["date"], DAY)

    def test_yard_pool_steps_count_in_meters(self):
        # Spike S0.3: a distance step's value is meters in a yard pool too.
        steps = [step("interval", "distance", 100.0)] * 40

        def swim(unit):
            cur = curated(*steps, sport="swimming")
            if unit:
                cur["pool_length"], cur["pool_length_unit"] = 25.0, unit
            return ds.classify_workout(entry("Swim", "swimming"), cur)["km"]

        self.assertEqual(swim(None), 4.0)
        self.assertEqual(swim("meter"), 4.0)
        self.assertEqual(swim("yard"), 4.0)

    def test_training_device_choice(self):
        latest = {
            "1": {"acuteTrainingLoadDTO": {"acwrStatus": "LOW"}},
            "2": {"primaryTrainingDevice": True, "acuteTrainingLoadDTO": {"acwrStatus": "HIGH"}},
        }
        self.assertEqual(ds.pick_training_device(latest)["acuteTrainingLoadDTO"]["acwrStatus"], "HIGH")
        del latest["2"]["primaryTrainingDevice"]
        self.assertEqual(ds.pick_training_device(latest)["acuteTrainingLoadDTO"]["acwrStatus"], "LOW")
        self.assertEqual(ds.pick_training_device(None), {})

    def test_load_fixture(self):
        self.assertEqual(
            ds.extract_load(fixture("training_status")),
            {"acute": 640, "chronic": 582, "acwr": 1.1, "acwr_status": "OPTIMAL", "acwr_percent": 44},
        )

    def test_load_acwr_from_loads_not_garmins_cut_ratio(self):
        latest = {
            "1": {
                "primaryTrainingDevice": True,
                "acuteTrainingLoadDTO": {
                    "dailyTrainingLoadAcute": 1390,
                    "dailyTrainingLoadChronic": 1000,
                    "dailyAcuteChronicWorkloadRatio": 1.3,
                    "acwrStatus": "OPTIMAL",
                },
            }
        }
        load = ds.extract_load({"mostRecentTrainingStatus": {"latestTrainingStatusData": latest}})
        self.assertEqual(load["acwr"], 1.39)
        ids = [f["id"] for f in ds.evaluate_rules({}, load, [])[0]]
        self.assertIn("load_rising", ids)

    def test_schedule_entries(self):
        self.assertIsNone(ds.schedule_entries({"data": None, "errors": [{"message": "x"}]}))
        # 1.4.1 review C27: a data object with a null field and errors is an unknown calendar, as weekly reads it
        partial = {"data": {"workoutScheduleSummariesScalar": None}, "errors": [{"message": "x"}]}
        self.assertIsNone(ds.schedule_entries(partial))
        self.assertIsNone(ws.parse_schedule(partial, dt.date(2026, 12, 7), dt.date(2026, 12, 13)))
        self.assertEqual(ds.schedule_entries({"data": {"workoutScheduleSummariesScalar": None}}), [])
        rest = {"data": {"workoutScheduleSummariesScalar": [entry(isRestDay=True), entry("Run")]}}
        self.assertEqual([e["workoutName"] for e in ds.schedule_entries(rest)], ["Run"])

    def test_key_paths_mask_device_ids(self):
        raw = {"latestTrainingStatusData": {"3141592653": {"acwr": 1}}, "list": [{"x": 1}]}
        paths = ds.safe_key_paths(raw)
        self.assertIn("latestTrainingStatusData.<id>", paths)
        self.assertNotIn("3141592653", " ".join(paths))
        self.assertIn("list[].x", paths)


# --- today's finished activities, reading times, every null in "missing" ------


class TodayDone(unittest.TestCase):
    def test_finished_activity_is_listed_and_printed(self):
        data = default_data()
        acts = fixture("activities_today")
        acts[0]["activityName"] = "Morning\u200b run"
        data[f"activities:{DAY}"] = acts
        out = build(FakeClient(data), text_format="markdown")
        self.assertEqual(
            out["today_done"],
            [
                {
                    "sport": "run",
                    "type": "running",
                    "name": "Morning run",
                    "start_local": "05:10",
                    "minutes": 46,
                    "km": 6.9,
                    "avg_hr": 134,
                    "max_hr": 148,
                    "load": 58,
                    "aerobic_te": 2.5,
                    "anaerobic_te": 0.1,
                }
            ],
        )
        self.assertIn("- Done today: 05:10 run 46 min 6.9 km, load 58", out["text"].split("\n"))
        # Additive: yesterday's sessions keep their shape; the run completes the planned easy run as before.
        self.assertNotIn("start_local", out["load"]["yesterday"][0])
        self.assertEqual((out["level"], out["recommendation"], out["flags"]), ("green", "done_today", []))

    def test_failed_search_is_null_and_missing(self):
        out = build(FakeClient(fail={f"activities:{DAY}": RuntimeError("x")}), text_format="markdown")
        self.assertIsNone(out["today_done"])
        self.assertIn("today_done", out["missing"])
        self.assertNotIn("Done today", out["text"])

    def test_many_activities_stay_within_the_word_budget(self):
        data = default_data()
        data[f"activities:{DAY}"] = fixture("activities_today") * 12
        text = build(FakeClient(data), text_format="markdown")["text"]
        self.assertLessEqual(sc.word_count(text), ds.MAX_WORDS)
        self.assertIn("Done today", text)


class ReadingTimes(unittest.TestCase):
    def test_readiness_and_recovery_from_different_readings(self):
        wake = row("2026-03-18T06:10:00.0", ds.WAKEUP_CONTEXT, minutes=240, score=94)
        ride = row("2026-03-18T09:40:00.0", ds.POST_EXERCISE_CONTEXT, minutes=900, score=77)
        out = readiness([ride, wake, PRE_SLEEP], is_today=False)
        self.assertEqual((out["readiness"], out["readiness_at"], out["readiness_latest"]), (94, "06:10", 77))
        self.assertEqual((out["recovery_hours"], out["recovery_hours_at"]), (15.0, "09:40"))

    def test_latest_only_when_another_row_differs(self):
        out = readiness([WAKE, PRE_SLEEP], is_today=False)
        self.assertEqual(
            (out["readiness_at"], out["readiness_latest"], out["recovery_hours_at"]), ("06:10", None, "06:10")
        )
        same = row("2026-03-18T09:40:00.0", ds.POST_EXERCISE_CONTEXT, minutes=900, score=63)
        self.assertIsNone(readiness([same, WAKE], is_today=False)["readiness_latest"])
        # A pre-sleep row alone is no morning reading: no score, no time, no "latest".
        out = readiness([PRE_SLEEP], is_today=False)
        self.assertEqual(
            (out["readiness_at"], out["readiness_latest"], out["recovery_hours_at"]), (None, None, "00:13")
        )

    def test_gmt_timestamp_is_shown_in_the_report_zone(self):
        out = readiness(fixture("readiness"), is_today=False)  # timestamp 03:58:41 GMT, Athens UTC+2
        self.assertEqual((out["readiness_at"], out["recovery_hours_at"]), ("05:58", "05:58"))


class BodyBatteryWake(unittest.TestCase):
    def test_wake_value_beside_the_latest(self):
        out = ds.extract_stats({"bodyBatteryMostRecentValue": 30, "bodyBatteryAtWakeTime": 82})
        self.assertEqual((out["body_battery"], out["body_battery_wake"]), (30, 82))
        self.assertIsNone(ds.extract_stats({"bodyBatteryAtWakeTime": -1})["body_battery_wake"])

    def test_in_the_debug_slim(self):
        out = build(include_sources=True)
        self.assertEqual(out["debug"]["stats"]["slim"]["bodyBatteryAtWakeTime"], 64)
