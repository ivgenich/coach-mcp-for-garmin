"""Same question, same answer: the tools that answer from the same Garmin data agree on it.

One synthetic world (four weeks of nights, HRV and resting heart rate, two weeks of activities, a calendar and a
stored plan) is served to every tool by one fake client, and the answers are compared with each other, never with
numbers written here: get_daily_status, get_weekly_status, compare_periods, the history's stored days and weeks, and
the plan tools' readers. The week is the one the clocks go back in (Athens, 25 October 2026), Monday to Sunday, so the
history's calendar week and the status tools' seven days are the same days.

Where two tools differ on purpose, the test says so and pins the difference (class Differences).
"""

from __future__ import annotations

import asyncio
import copy
import datetime as dt
import threading
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

import checkin_tools
import compare_periods as cp
import daily_status as ds
import history_extract as hx
import plan_tools as pt
import plan_tools.snapshot as snapshot
import plan_tracking as tr
import status_common as sc
import test_deep_tracking_reports as deep
import test_weekly_status as tws
import weekly_status as ws

TZ_NAME = "Europe/Athens"
TZ = ZoneInfo(TZ_NAME)
START, END = dt.date(2026, 10, 19), dt.date(2026, 10, 25)  # Monday, Sunday
BEFORE = START - dt.timedelta(days=7)
NOW = dt.datetime(2026, 10, 26, 6, 30, tzinfo=TZ)
WEEK = [START + dt.timedelta(days=i) for i in range(7)]
FORTNIGHT = [BEFORE + dt.timedelta(days=i) for i in range(14)]
SPORTS = ("run", "bike", "swim", "other")
# The daily rules the history can check: it stores no readiness, load or workouts.
HEALTH_FLAGS = ("low_hrv", "hrv_low_trend", "high_rhr", "short_sleep", "sleep_debt")
PROFILE = deep.PROFILE


def activity(aid, day, clock, kind, minutes, km, load, hr=140, **more):
    """One item of Garmin's activity list, filed under `day` (its local date)."""
    return {
        "filed": day,
        "activityId": aid,
        "activityName": "IGNORE ME",
        "activityType": {"typeKey": kind},
        "startTimeLocal": f"{day.isoformat()} {clock}",
        "duration": minutes * 60.0,
        "distance": None if km is None else km * 1000.0,
        "averageHR": hr,
        "activityTrainingLoad": load,
        **more,
    }


def activities():
    d = WEEK
    late_gmt = f"{d[5].isoformat()} 21:30:00"  # Sunday 00:30 in Athens (UTC+3 until 04:00 that night)
    return [
        activity(101, d[0], "00:10:00", "running", 48.25, 8.123, 91.4),
        activity(102, d[1], "06:30:00", "virtual_ride", 75.5, None, 80.2),  # an indoor ride without a distance
        activity(103, d[1], "19:00:00", "lap_swimming", 41.2, 1.8, 40.0),
        activity(104, d[2], "07:00:00", "strength_training", 35.0, 0.0, 22.6),
        activity(105, d[3], "23:50:00", "treadmill_running", 62.4, 11.05, 120.3),  # ends on the next day
        activity(106, d[5], "08:00:00", "road_biking", 151.0, 70.4, 160.8),
        activity(
            107, d[6], "00:30:00", "trail_running", 95.9, 14.75, 140.1, startTimeLocal=None, startTimeGMT=late_gmt
        ),
        activity(108, d[6], "03:30:00", "walking", 30.0, 2.4, 5.0),  # in the hour the clocks repeat
        activity(91, BEFORE, "07:00:00", "running", 40.0, 7.0, 70.0),
        activity(92, BEFORE + dt.timedelta(days=2), "07:00:00", "road_biking", 120.0, 55.0, 110.0),
        activity(93, BEFORE + dt.timedelta(days=6), "23:59:59", "running", 50.0, 9.0, 88.0),
    ]


def night(day, seconds):
    return {
        "dailySleepDTO": {
            "calendarDate": day.isoformat(),
            "userProfilePK": PROFILE,
            "sleepTimeSeconds": seconds,
            "sleepScores": {"overall": {"value": 70}},
        },
        "avgOvernightHrv": 60.0,
    }


def hrv(day, last_night, weekly):
    return {
        "userProfilePk": PROFILE,
        "hrvSummary": {
            "calendarDate": day.isoformat(),
            "lastNightAvg": last_night,
            "weeklyAvg": weekly,
            "status": "BALANCED",
            "baseline": {"lowUpper": 48, "balancedLow": 55, "balancedUpper": 72},
        },
    }


def training(acute, chronic, status):
    return {
        "mostRecentTrainingStatus": {
            "latestTrainingStatusData": {
                "72000001": {
                    "deviceId": 72000001,
                    "primaryTrainingDevice": True,
                    "acuteTrainingLoadDTO": {
                        "dailyTrainingLoadAcute": acute,
                        "dailyTrainingLoadChronic": chronic,
                        "acwrStatus": status,
                    },
                }
            }
        }
    }


class World:
    """The one fake Garmin client; it serves the search by date range, newest first, page by page."""

    garmin_connect_activities = "/activitylist-service/activities/search/activities"

    def __init__(self):
        self._lock = threading.Lock()
        self.activities = activities()
        self.entries = []
        self.sleep = {d: 7 * 3600 for d in FORTNIGHT}
        # 21,590 s is 5.997 h: 6.0 h as both status tools round it, so no short night
        self.sleep.update({WEEK[1]: 5 * 3600, WEEK[3]: 5 * 3600 + 1800, WEEK[4]: 5 * 3600, WEEK[5]: 21590})
        self.sleep[WEEK[6]] = None  # not synced
        self.hrv = {END - dt.timedelta(days=i): (62, 62) for i in range(35)}
        self.hrv.update({WEEK[2]: (50, 60), WEEK[4]: (54, 54), WEEK[5]: (54, 53), WEEK[6]: (53, 52)})
        self.rhr = {d: (48, 48) for d in FORTNIGHT}
        self.rhr[WEEK[3]] = (55, 49)
        self.load = {d: (500 + 10 * i, 450, "OPTIMAL") for i, d in enumerate(FORTNIGHT)}
        self.load[WEEK[6]] = (700, 451, "HIGH")

    def connectapi(self, path, params=None):
        if path != self.garmin_connect_activities:
            return {}
        first, last = (dt.date.fromisoformat(params[k]) for k in ("startDate", "endDate"))
        at, limit = int(params.get("start") or 0), int(params["limit"])
        found = [a for a in self.activities if first <= a["filed"] <= last]
        found.sort(key=lambda a: (a["filed"], str(a["startTimeLocal"])), reverse=True)
        return [{k: v for k, v in a.items() if k != "filed"} for a in copy.deepcopy(found[at : at + limit])]

    def get_sleep_data(self, day):
        seconds = self.sleep.get(dt.date.fromisoformat(day))
        return night(dt.date.fromisoformat(day), seconds) if seconds else {"dailySleepDTO": {"calendarDate": None}}

    def get_hrv_data(self, day):
        date = dt.date.fromisoformat(day)
        return hrv(date, *self.hrv[date]) if date in self.hrv else {}

    def get_stats(self, day):
        date = dt.date.fromisoformat(day)
        rest, week = self.rhr.get(date, (None, None))
        return {
            "calendarDate": day,
            "userProfileId": PROFILE,
            "restingHeartRate": rest,
            "lastSevenDaysAvgRestingHeartRate": week,
        }

    def get_training_status(self, day):
        date = dt.date.fromisoformat(day)
        return training(*self.load[date]) if date in self.load else {}

    def query_garmin_graphql(self, query):
        shown = [e for e in self.entries if e["scheduleDate"] in self._asked(query)]
        return {"data": {"workoutScheduleSummariesScalar": copy.deepcopy(shown)}}

    @staticmethod
    def _asked(query):
        text = query["query"] if isinstance(query, dict) else str(query)
        days = sorted(set(tws.re.findall(r"\d{4}-\d\d-\d\d", text)))
        first, last = dt.date.fromisoformat(days[0]), dt.date.fromisoformat(days[-1])
        return {(first + dt.timedelta(days=i)).isoformat() for i in range((last - first).days + 1)}

    def get_training_readiness(self, day):
        return []

    def get_workout_by_id(self, workout_id):
        return {}

    def get_device_last_used(self):
        return {"userProfileNumber": PROFILE}

    def get_devices(self):
        return []

    def get_weigh_ins(self, start, end):
        return {}

    def get_gear(self, number):
        return []

    def get_activity_details(self, activity_id, maxchart=2000, maxpoly=4000):
        return {}

    def download_activity(self, activity_id, dl_fmt=None):
        return b"FIT-BYTES"


class Same(deep.Quiet):
    def setUp(self):
        super().setUp()
        self.world = World()

    # --- each tool's answer -------------------------------------------------------------------------------

    def daily(self, day, **kw):
        return asyncio.run(ds.build_daily_status(self.world, day.isoformat(), tz=TZ_NAME, now=NOW, **kw))

    def weekly(self, end=END, **kw):
        with mock.patch.object(ws.fetch, "_load_fit_helpers", tws.fit_helpers()):
            return asyncio.run(ws.build_weekly_status(self.world, end.isoformat(), tz=TZ_NAME, now=NOW, **kw))

    def compared(self, start=START, end=END):
        out = asyncio.run(cp.build_comparison(self.world, start.isoformat(), end.isoformat(), tz=TZ_NAME, now=NOW))
        self.assertTrue(out["period"]["complete"] and out["baseline"]["complete"])
        return out

    def raw(self, first, last):
        params = {"startDate": first.isoformat(), "endDate": last.isoformat(), "limit": "1000"}
        return self.world.connectapi(self.world.garmin_connect_activities, params=params)

    def stored_days(self):
        """The history's row of each day it needs for the week, as the worker makes it."""
        out = {}
        for back in range(35):
            day = END - dt.timedelta(days=back)
            payloads = {
                "stats": self.world.get_stats(day.isoformat()),
                "sleep": self.world.get_sleep_data(day.isoformat()),
                "hrv": self.world.get_hrv_data(day.isoformat()),
                "activities": self.raw(day, day),
            }
            out[day] = hx.day_numbers(day, payloads, TZ, "full")
        return out

    def stored_week(self, days=None):
        load = hx.load_numbers(self.world.get_training_status(END.isoformat()), "full")
        before = hx.load_numbers(self.world.get_training_status((START - dt.timedelta(days=1)).isoformat()), "full")
        days = self.stored_days() if days is None else days
        return hx.week_numbers(START, days, mode="full", load=load, chronic_week_ago=before["load_chronic"])


class Volume(Same):
    def test_a_weeks_sessions_distance_and_time(self):
        weekly, compared, stored = self.weekly()["volume"], self.compared(), self.stored_week()
        for prefix, block in (("", compared["period"]), ("prev_", compared["baseline"])):
            for sport in SPORTS:
                with self.subTest(sport=sport, week=prefix or "this"):
                    want = tuple(weekly[sport][prefix + key] for key in ("sessions", "km", "hours", "hhmm"))
                    got = block["by_sport"].get(sport) or {"sessions": 0, "km": 0.0, "hours": 0.0, "hhmm": "0:00"}
                    self.assertEqual(tuple(got[key] for key in ("sessions", "km", "hours", "hhmm")), want)
            self.assertEqual(block["total"]["hours"], weekly[prefix + "total_hours"])
        self.assertEqual(compared["change"]["total"]["hours"]["pct"], weekly["change_pct"])
        for sport in SPORTS:
            self.assertEqual(
                tuple(stored[f"{sport}_{key}"] for key in ("sessions", "km", "hours")),
                tuple(weekly[sport][key] for key in ("sessions", "km", "hours")),
                sport,
            )
        self.assertEqual(
            (stored["total_hours"], stored["prev_total_hours"], stored["change_pct"], stored["sessions"]),
            (weekly["total_hours"], weekly["prev_total_hours"], weekly["change_pct"], 8),
        )

    def test_a_days_sessions_distance_time_load_and_heart_rate(self):
        stored = self.stored_days()
        for day in FORTNIGHT:
            with self.subTest(day=day.isoformat()):
                done = self.daily(day)["today_done"]
                yesterday = self.daily(day + dt.timedelta(days=1))["load"]["yesterday"]
                rows = self.compared(day, day)["period"]["activities"]
                self.assertEqual([{k: v for k, v in s.items() if k != "start_local"} for s in done], yesterday)
                self.assertEqual(
                    [(s["sport"], s["type"], s["minutes"], s["load"], s["avg_hr"]) for s in done],
                    [(r["sport"], r["type"], sc.rnd(r["min"]), r["load"], r["avg_hr"]) for r in rows],
                )
                for s, r in zip(done, rows):  # the daily report shows one decimal, compare_periods' rows two
                    self.assertAlmostEqual(s["km"] or 0.0, r["km"], delta=0.0501)
                self.assertEqual(stored[day]["sessions"], len(done))
                for sport in SPORTS:
                    mine = [s for s in done if s["sport"] == sport]
                    self.assertEqual(stored[day][f"{sport}_sessions"], len(mine))
                    self.assertAlmostEqual(
                        stored[day][f"{sport}_meters"] / 1000, sum(s["km"] or 0 for s in mine), delta=0.101
                    )

    def test_the_days_add_up_to_the_week(self):
        weekly, stored = self.weekly()["volume"], self.stored_days()
        for sport in SPORTS:
            self.assertEqual(sum(stored[d][f"{sport}_sessions"] for d in WEEK), weekly[sport]["sessions"])
            self.assertEqual(round(sum(stored[d][f"{sport}_seconds"] for d in WEEK) / 3600, 2), weekly[sport]["hours"])
        loads = [s["load"] for d in WEEK for s in self.daily(d)["today_done"]]
        total = self.compared()["period"]["total"]
        self.assertEqual(len(loads), total["sessions"])
        self.assertAlmostEqual(sum(loads), total["load"], delta=len(loads) / 2)  # each day's loads are rounded

    def test_an_activity_listed_twice_counts_once_everywhere(self):
        self.world.activities.append(copy.deepcopy(self.world.activities[0]))
        self.test_a_weeks_sessions_distance_and_time()
        self.test_a_days_sessions_distance_time_load_and_heart_rate()
        self.test_the_tracked_plan_reads_the_same_activities()

    def test_the_tracked_plan_reads_the_same_activities(self):
        items = self.raw(BEFORE, END)
        tracked = tr.normalize_activities(items, TZ)
        rows = [r for name in ("period", "baseline") for r in self.compared()[name]["activities"]]
        self.assertEqual(
            sorted(
                (a["date"].isoformat(), round(a["duration_s"] / 60, 1), round((a["distance_m"] or 0) / 1000, 2))
                for a in tracked
            ),
            sorted((r["start"][:10], r["min"], r["km"]) for r in rows),
        )

    def test_a_new_plan_starts_from_the_same_volume(self):
        # Without the item that has no local start (class Differences).
        self.world.activities = [a for a in self.world.activities if a["startTimeLocal"]]
        items = self.raw(BEFORE, END)
        # metres for a run or swim, seconds for a ride, by calendar week
        weekly = self.weekly()["volume"]
        for sport, unit, key in (("run", 1000, "km"), ("swim", 1000, "km"), ("bike", 3600, "hours")):
            volume, counts, _ = snapshot.sport_history(items, NOW.date(), sport)
            for back, prefix in ((-1, ""), (-2, "prev_")):
                with self.subTest(sport=sport, week=prefix or "this"):
                    shown = round(volume[back] / unit, 1 if key == "km" else 2)
                    self.assertEqual(
                        (counts[back], shown), (weekly[sport][prefix + "sessions"], weekly[sport][prefix + key])
                    )
        loads = snapshot.activity_loads(items, NOW.date())
        total = sum(x.load for x in loads if START <= x.date <= END)
        self.assertEqual(sc.rnd(total), self.compared()["period"]["total"]["load"])


class LoadAndFlags(Same):
    def test_garmins_load_on_the_same_date(self):
        weekly, stored = self.weekly()["load"], self.stored_week()
        daily = self.daily(END)["load"]
        for key in ("acute", "chronic", "acwr", "acwr_status"):
            self.assertEqual(
                (daily[key], stored[key if key.startswith("acwr") else f"load_{key}"]), (weekly[key],) * 2, key
            )
        week_ago = self.daily(START - dt.timedelta(days=1))["load"]["chronic"]
        self.assertEqual((weekly["chronic_7d_ago"], stored["load_chronic_7d_ago"]), (week_ago, week_ago))

    def test_the_load_flag_follows_garmins_status_in_both_reports(self):
        for status, fires in (("LOW", False), ("OPTIMAL", False), ("HIGH", True), ("VERY_HIGH", True)):
            self.world.load[END] = (600, 500, status)
            with self.subTest(status=status):
                self.assertEqual("load_spike" in ids(self.daily(END)), fires)
                self.assertEqual("load_high" in ids(self.weekly()), fires)
                self.assertEqual("load_high" in self.stored_week()["flags"], fires)

    def test_a_days_flags_are_the_histories(self):
        stored, seen = self.stored_days(), set()
        for day in WEEK:
            before = [stored[day - dt.timedelta(days=i)] for i in (1, 2)]
            kept = hx.day_flags(stored[day], *before)
            daily = self.daily(day)
            flags = [f for f in ids(daily) if f in HEALTH_FLAGS]
            seen.update(flags)
            with self.subTest(day=day.isoformat()):
                self.assertEqual(kept["flags"], flags)
                if ids(daily) == flags:  # no flag of a rule the history cannot check
                    self.assertEqual(kept["level"], daily["level"])
        self.assertEqual(seen, set(HEALTH_FLAGS))  # the world fires each of them

    def test_a_weeks_flags_and_level_are_the_histories(self):
        weekly, stored = self.weekly(), self.stored_week()
        self.assertEqual(stored["flags"], ids(weekly))
        self.assertIn("short_nights", stored["flags"])
        self.assertEqual(stored["level"], weekly["level"])

    def test_the_short_nights_of_the_week_are_the_days_with_a_sleep_flag(self):
        short = [d for d in WEEK if {"short_sleep", "sleep_debt"} & set(ids(self.daily(d)))]
        self.assertEqual(self.weekly()["sleep"]["nights_under_6h"], len(short))
        self.assertEqual(self.stored_week()["nights_under_6h"], len(short))

    def test_the_weeks_hrv_is_its_last_days(self):
        daily, weekly = self.daily(END)["recovery"], self.weekly()["hrv"]
        self.assertEqual((weekly["avg_7d"], weekly["status"]), (daily["hrv_7d"], daily["hrv_status"]))
        self.assertEqual(weekly["balanced_low"], daily["hrv_range"]["balanced_low"])


def ids(status):
    return [f["id"] for f in status["flags"]]


class Words(unittest.TestCase):
    def test_sharp_means_sharp_pain_in_every_tool_that_stores_it(self):
        # Until 1.4.5 log_feedback also asked for sharp on localised pain: a dull ache at one spot was a red flag in
        # one tool and none in the other.
        for text in (pt.FEEDBACK_DESCRIPTION, pt.ACTIVITY_DESCRIPTION, checkin_tools.log_description()):
            self.assertIn("and sharp (true ", text)
            self.assertNotRegex(text, "(?i)locali[sz]ed")


class PlanWorld(Same):
    """The calendar and the stored plan hold the same sessions; the plan is tracked by the real plan_tracking."""

    TYPES = {"run": "running", "bike": "cycling", "swim": "swimming"}

    def follow(self, sessions):
        made = [dict(deep.session(k, d, km=km, minutes=m), sport=s) for k, d, s, km, m in sessions]
        store, _, pid = deep.plan_store(made, start=BEFORE, created=dt.datetime(2026, 10, 1, tzinfo=dt.timezone.utc))
        self.use(store)
        self.world.entries = [
            deep.entry(7000 + i, day, sport=self.TYPES[sport]) for i, (_, day, sport, _, _) in enumerate(sessions)
        ]
        for i, (key, day, *_rest) in enumerate(sessions):
            row = {"workout_key": key, "version": 1, "date_local": day, "role": "easy", "dto_hash": "0" * 64}
            store.put_workout(pid, {**row, "state": "scheduled", "garmin_workout_id": 7000 + i})


class Plan(PlanWorld):
    SESSIONS = (
        # key, day, sport, km, minutes: what was done
        ("20261019-run", WEEK[0], "run", 8.0, 48),  # done
        ("20261020-bike", WEEK[1], "bike", None, 75),  # done
        ("20261021-run", WEEK[2], "run", 10.0, 60),  # done the day after, in the evening
        ("20261024-bike", WEEK[5], "bike", None, 150),  # done
        ("20261025-run", WEEK[6], "run", 14.0, 90),  # done at 00:30, listed without a local start
    )

    def test_done_means_the_same_in_the_week_the_plan_and_each_day(self):
        self.follow(self.SESSIONS)
        weekly = self.weekly()
        calendar, plan = weekly["plan"], weekly["training_plan"]
        self.assertEqual((calendar["due"], calendar["completed"]), (5, 5))
        self.assertEqual((plan["planned"], plan["done"], plan["partial"]), (5, 5, 0))
        self.assertEqual((calendar["on_planned_day"], calendar["moved"]), (4, plan["moved"]))
        links = {key: self.daily(day)["plan"]["link_status"] for key, day, *_ in self.SESSIONS}
        self.assertEqual(sum(1 for s in links.values() if str(s).startswith("done")), plan["done"], links)

    def test_a_missed_session_is_missed_in_both(self):
        swim = ("20261019-swim", WEEK[0], "swim", 3.0, 70)  # the week's swim was the day after: moved
        run = ("20261017-run", BEFORE + dt.timedelta(days=5), "run", 9.0, 55)  # not in this week
        self.follow((swim, run))
        self.world.activities = [a for a in self.world.activities if a["activityId"] != 103]
        weekly = self.weekly()
        self.assertEqual((weekly["plan"]["due"], weekly["plan"]["completed"]), (1, 0))
        self.assertEqual((weekly["training_plan"]["planned"], weekly["training_plan"]["done"]), (1, 0))
        self.assertEqual(ids(weekly).count("low_completion"), 0)  # under 3 workouts due


class Differences(PlanWorld):
    """Where the tools differ: documented rules first (a change here is a change of the page too), then two known gaps."""

    def test_without_garmins_status_only_the_daily_report_reads_the_ratio(self):
        # docs/daily-status.md: "with no status, ACWR > 1.5"; docs/weekly-status.md: load_high is Garmin's own status.
        self.world.load[END] = (900, 300, None)
        self.assertIn("load_spike", ids(self.daily(END)))
        self.assertNotIn("load_high", ids(self.weekly()))
        self.assertNotIn("load_high", self.stored_week()["flags"])

    def test_a_short_session_completes_a_workout_but_is_partial_in_the_plan(self):
        # docs/daily-status.md and docs/weekly-status.md: the calendar matches by date and sport, not by size; the
        # plan's tracking calls under 80% of the planned size partly done.
        self.follow((("20261019-run", WEEK[0], "run", 20.0, 120),))
        weekly, daily = self.weekly(), self.daily(WEEK[0])
        self.assertEqual((weekly["plan"]["completed"], daily["today"][0]["completed"]), (1, True))
        self.assertEqual((weekly["training_plan"]["done"], weekly["training_plan"]["partial"]), (0, 1))
        self.assertEqual(daily["plan"]["link_status"], "partial")

    def test_the_daily_report_does_not_count_a_workout_done_on_another_day(self):
        # docs/weekly-status.md: the week allows a day early or two late; "The daily status keeps the same-day rule".
        self.follow((("20261021-run", WEEK[2], "run", 10.0, 60),))
        self.assertEqual(self.weekly()["plan"]["moved"], 1)
        self.assertFalse(self.daily(WEEK[2])["today"][0]["completed"])

    # Known gaps (1.4.5). Garmin has not been seen to send either; closing them moves a recommendation or a new plan,
    # so each needs its own change with a rules version. When one is closed, move its case to the classes above.

    def test_gap_one_activity_listed_twice_completes_two_workouts(self):
        # The daily report shows it once, and still pairs both listings with a workout: done_today, one run left to do.
        self.follow((("20261019-run", WEEK[0], "run", 8.0, 48),))
        self.world.entries.append(deep.entry(7900, WEEK[0], sport="running"))
        self.world.activities.append(copy.deepcopy(self.world.activities[0]))
        daily, weekly = self.daily(WEEK[0]), self.weekly()
        self.assertEqual(len(daily["today_done"]), 1)
        self.assertEqual([w["completed"] for w in daily["today"]], [True, True])
        self.assertEqual((weekly["plan"]["due"], weekly["plan"]["completed"]), (2, 1))

    def test_gap_a_new_plan_misses_a_run_without_a_local_start_and_counts_a_double(self):
        # plan_tools.snapshot reads startTimeLocal only and does not look at the id; the other tools fall back to
        # startTimeGMT and count an id once.
        weekly = self.weekly()["volume"]["run"]
        runs = snapshot.sport_history(self.raw(BEFORE, END), NOW.date(), "run")[1]
        self.assertEqual((weekly["sessions"], runs[-1]), (3, 2))
        self.world.activities.append(copy.deepcopy(self.world.activities[0]))
        runs = snapshot.sport_history(self.raw(BEFORE, END), NOW.date(), "run")[1]
        self.assertEqual((self.weekly()["volume"]["run"]["sessions"], runs[-1]), (3, 3))  # one missed, one doubled


if __name__ == "__main__":
    unittest.main()
