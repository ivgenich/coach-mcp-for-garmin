"""Tracking and the status reports for multisport plans (rules v4, step D): sessions keyed by slot (-swim, -bike,
-run, -brick, -race), each matched with activities of its own sport, two sessions on a day, `plans` in the daily
status and `by_sport` in the weekly counts. Synthetic plans and activities only. Standard library only.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import unittest
from unittest import mock

import plan_store as ps
import plan_tools as pt
import plan_tracking as tr
import weekly_status as ws

UTC = dt.timezone.utc
D = dt.date
WEEK = D(2026, 11, 30)  # a Monday
RACE = D(2027, 6, 6)


def week_body(sessions, start=WEEK):
    return {
        "weeks": [
            {
                "week": 1,
                "start": start.isoformat(),
                "end": (start + dt.timedelta(days=6)).isoformat(),
                "sessions": sessions,
            }
        ],
        "content_hash": "x",
    }


def ses(key, role, km, minutes, sport=None, hard=False):
    out = {
        "key": key,
        "date": f"{key[:4]}-{key[4:6]}-{key[6:8]}",
        "role": role,
        "km": km,
        "minutes": minutes,
        "hard_or_long": hard,
    }
    if sport is not None:
        out["sport"] = sport
    return out


def tri_week():
    return [
        ses("20261201-swim", "easy", 1.5, 35, "swim"),
        ses("20261201-run", "easy", 8.0, 48),
        ses("20261202-bike", "threshold", 0.0, 60, "bike", hard=True),
        ses("20261203-swim", "threshold", 2.0, 45, hard=True),  # no "sport": from the key
        ses("20261205-bike", "long", 0.0, 150, "bike", hard=True),
        ses("20261205-brick", "brick", 4.0, 20, hard=True),  # the brick run: a run
        ses("20261206-run", "long", 16.0, 100, hard=True),
    ]


def act(aid, day, sport, minutes, km=None, hour=7):
    out = {
        "activityId": aid,
        "activityType": {"typeKey": sport},
        "startTimeLocal": f"{day} {hour:02d}:00:00",
        "duration": minutes * 60.0,
        "activityName": "IGNORE ME",
    }
    if km is not None:
        out["distance"] = km * 1000.0
    return out


def tri_acts():
    return [
        act(501, "2026-12-01", "open_water_swimming", 36, 1.5, hour=6),
        act(502, "2026-12-01", "running", 47, 8.0, hour=18),
        act(503, "2026-12-02", "indoor_cycling", 62),
        act(504, "2026-12-03", "lap_swimming", 30, 1.0),
        act(505, "2026-12-05", "virtual_ride", 155, 70.0),
        act(506, "2026-12-05", "running", 21, 4.1, hour=11),
        act(507, "2026-12-06", "cycling", 30, 12.0),
    ]


AFTER = D(2026, 12, 10)  # every session of WEEK settled


def links(sessions, activities):
    out = tr.compute_links(
        tr.plan_sessions(week_body(sessions)),
        [],
        tr.normalize_activities(activities, UTC),
        {},
        first=WEEK,
        last=WEEK + dt.timedelta(days=7),
        not_before=None,
        today=AFTER,
    )
    return {r["workout_key"]: (r["link_status"], r["linked_activity_id"]) for r in out}


class Sessions(unittest.TestCase):
    def test_sport_from_the_session_else_from_the_key(self):
        out = {s["key"]: s["sport"] for s in tr.plan_sessions(week_body(tri_week()))}
        self.assertEqual(
            out,
            {
                "20261201-swim": "swim",
                "20261201-run": "run",
                "20261202-bike": "bike",
                "20261203-swim": "swim",
                "20261205-bike": "bike",
                "20261205-brick": "run",
                "20261206-run": "run",
            },
        )
        bare = [
            {"key": k, "date": "2026-12-01", "role": "easy", "km": 1.0, "minutes": 10}
            for k in ("20261201-bike", "20261201-swim", "20261201-brick", "20261201-race", "20261201-run")
        ]
        self.assertEqual([s["sport"] for s in tr.plan_sessions(week_body(bare))], ["bike", "run", "run", "run", "swim"])
        self.assertEqual(tr.session_sport({"sport": "triathlon"}, "20261206-race"), tr.TRI)

    def test_activity_sports(self):
        acts = tr.normalize_activities(
            [
                act(i, "2026-12-01", k, 30)
                for i, k in enumerate(
                    (
                        "indoor_cycling",
                        "virtual_ride",
                        "road_biking",
                        "lap_swimming",
                        "open_water_swimming",
                        "treadmill_running",
                        "multi_sport",
                        "strength_training",
                    ),
                    start=1,
                )
            ],
            UTC,
        )
        self.assertEqual(
            [a["sport"] for a in acts], ["bike", "bike", "bike", "swim", "swim", "run", "tri", "strength_training"]
        )


class Matching(unittest.TestCase):
    def test_a_tri_week(self):
        self.assertEqual(
            links(tri_week(), tri_acts()),
            {
                "20261201-swim": ("done", 501),
                "20261201-run": ("done", 502),
                "20261202-bike": ("done", 503),
                "20261203-swim": ("partial", 504),
                "20261205-bike": ("done", 505),
                "20261205-brick": ("done", 506),
                "20261206-run": ("missed", None),
            },
        )

    def test_a_brick_without_its_run_is_missed_not_replaced_by_its_own_ride(self):
        out = links(tri_week(), [act(505, "2026-12-05", "virtual_ride", 155)])
        self.assertEqual(out["20261205-bike"], ("done", 505))
        self.assertEqual(out["20261205-brick"], ("missed", None))

    def test_replaced_ignores_the_activity_of_another_planned_session(self):
        sessions = [ses("20261201-swim", "easy", 1.5, 35, "swim"), ses("20261201-run", "easy", 8.0, 48)]
        # A long swim is the swim's: never the run's replacement.
        out = links(sessions, [act(601, "2026-12-01", "lap_swimming", 60, 2.5)])
        self.assertEqual(out, {"20261201-swim": ("done", 601), "20261201-run": ("missed", None)})
        # A ride that day (no ride planned) replaces the run.
        out = links(sessions, [act(601, "2026-12-01", "lap_swimming", 60, 2.5), act(602, "2026-12-01", "cycling", 45)])
        self.assertEqual(out, {"20261201-swim": ("done", 601), "20261201-run": ("replaced", 602)})
        # And a missed swim on a day with a run done and a ride: replaced by the ride only.
        out = links(sessions, [act(603, "2026-12-01", "running", 48, 8.0), act(604, "2026-12-01", "cycling", 30)])
        self.assertEqual(out, {"20261201-swim": ("replaced", 604), "20261201-run": ("done", 603)})

    def test_a_short_run_never_moves_to_a_session_of_another_sport(self):
        sessions = [ses("20261201-run", "long", 20.0, 120, hard=True), ses("20261201-swim", "easy", 1.0, 20, "swim")]
        out = links(sessions, [act(701, "2026-12-01", "running", 25, 5.0)])
        self.assertEqual(out["20261201-run"], ("partial", 701))
        self.assertEqual(out["20261201-swim"], ("missed", None))

    def test_two_runs_still_swap_within_the_sport(self):
        sessions = [ses("20261201-run", "long", 20.0, 120, hard=True), ses("20261201-brick", "brick", 4.0, 20)]
        out = links(sessions, [act(801, "2026-12-01", "running", 21, 4.0)])
        self.assertEqual(out, {"20261201-run": ("missed", None), "20261201-brick": ("done", 801)})

    def test_a_swim_is_partial_by_metres_or_minutes(self):
        sessions = [ses("20261201-swim", "long", 3.0, 70, "swim")]
        self.assertEqual(
            links(sessions, [act(901, "2026-12-01", "lap_swimming", 70, 2.3)])["20261201-swim"][0], "partial"
        )
        self.assertEqual(
            links(sessions, [act(901, "2026-12-01", "open_water_swimming", 68, 2.9)])["20261201-swim"][0], "done"
        )

    def test_a_triathlon_race_pairs_with_the_multisport_activity(self):
        sessions = [ses("20261206-race", "race", 51.5, 150, "tri", hard=True)]
        out = links(
            sessions, [act(950, "2026-12-06", "running", 40, 10.0), act(951, "2026-12-06", "multi_sport", 155, 51.5)]
        )
        self.assertEqual(out["20261206-race"], ("done", 951))

    def test_a_brick_recorded_as_one_multisport_activity_settles_its_ride_and_run(self):
        """Review 1.2.0 TW-3: it was ride `replaced` and brick run `missed`."""
        for type_key in ("multi_sport", "multisport", "triathlon"):
            with self.subTest(type_key=type_key):
                out = links(tri_week(), [act(990, "2026-12-05", type_key, 175, 74.0)])
                self.assertEqual((out["20261205-bike"], out["20261205-brick"]), (("done", 990), ("done", 990)))
        # Partial by the two sessions' minutes together (170): under 80% (136) is partial, exactly 80% done.
        out = links(tri_week(), [act(990, "2026-12-05", "multi_sport", 135)])
        self.assertEqual((out["20261205-bike"], out["20261205-brick"]), (("partial", 990), ("partial", 990)))
        out = links(tri_week(), [act(990, "2026-12-05", "multi_sport", 136)])
        self.assertEqual(out["20261205-brick"], ("done", 990))
        # A day late, as any match.
        out = links(tri_week(), [act(990, "2026-12-06", "multi_sport", 175)])
        self.assertEqual((out["20261205-bike"], out["20261205-brick"]), (("done_late", 990), ("done_late", 990)))
        # Garmin's legs (childTypes) must hold a ride and a run; transitions are left out.
        legs = dict(
            act(990, "2026-12-05", "multi_sport", 175),
            childIds=[1, 2, 3],
            childTypes=["cycling", "transition_v2", "running"],
        )
        self.assertEqual(links(tri_week(), [legs])["20261205-brick"], ("done", 990))
        # Re-review 1.2.0 TRACK-1: legs without the run pair the ride alone (judged on its 150 minutes) and leave
        # the brick run missed; it was ride `replaced` by the activity that holds it.
        swim_bike = dict(legs, childTypes=["open_water_swimming", "transition_v2", "cycling"])
        out = links(tri_week(), [swim_bike])
        self.assertEqual((out["20261205-bike"], out["20261205-brick"]), (("done", 990), ("missed", None)))
        ride_only = dict(act(990, "2026-12-05", "multi_sport", 150, 70.0), childTypes=["cycling"])
        out = links(tri_week(), [ride_only])
        self.assertEqual((out["20261205-bike"], out["20261205-brick"]), (("done", 990), ("missed", None)))
        out = links(tri_week(), [dict(ride_only, duration=119 * 60.0)])  # under 80% of the ride's 150
        self.assertEqual((out["20261205-bike"], out["20261205-brick"]), (("partial", 990), ("missed", None)))
        # A run leg only: the brick run; legs of neither sport pair with nothing (another sport's activity, as
        # any: it may replace a session it covers 80% of).
        out = links(tri_week(), [dict(act(990, "2026-12-05", "multi_sport", 20), childTypes=["running"])])
        self.assertEqual(out["20261205-brick"], ("done", 990))
        self.assertNotEqual(out["20261205-bike"][1], 990)
        out = links(tri_week(), [dict(act(990, "2026-12-05", "multi_sport", 40), childTypes=["lap_swimming"])])
        self.assertEqual((out["20261205-bike"], out["20261205-brick"]), (("missed", None), ("replaced", 990)))

    def test_a_multisport_activity_takes_only_the_brick_part_left_without_an_activity(self):
        # The ride recorded on its own, the run with the multisport profile: the ride keeps its ride.
        out = links(tri_week(), [act(505, "2026-12-05", "cycling", 150), act(990, "2026-12-05", "multi_sport", 20)])
        self.assertEqual((out["20261205-bike"], out["20261205-brick"]), (("done", 505), ("done", 990)))
        # Both recorded on their own: the multisport activity (a second one that day) pairs with nothing.
        out = links(tri_week(), tri_acts() + [act(990, "2026-12-05", "multi_sport", 175)])
        self.assertEqual((out["20261205-bike"], out["20261205-brick"]), (("done", 505), ("done", 506)))
        # A day without a brick: a multisport activity is not a ride or a run.
        out = links([ses("20261201-run", "easy", 8.0, 48)], [act(990, "2026-12-01", "multi_sport", 60)])
        self.assertEqual(out["20261201-run"], ("replaced", 990))


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


def stored_plan(sessions, start=WEEK, activated=dt.datetime(2026, 11, 20, 6, 0, tzinfo=UTC), profile="123456"):
    clock = Clock(activated)
    store = ps.MemoryPlanStore(clock=clock)
    fp = store.account_fp(profile)
    pid, _, _ = store.save_preview(
        fp, None, RACE, 1, {"race_date": RACE.isoformat()}, week_body(sessions, start), "a" * 64
    )
    store.move_plan(pid, "active")
    clock.now = activated + dt.timedelta(days=30)
    return store, fp, pid


class Readers(unittest.TestCase):
    def setUp(self):
        self.store, self.fp, self.pid = stored_plan(tri_week())
        tr.refresh_links(
            self.store,
            self.fp,
            D(2026, 12, 6),
            tri_acts(),
            [],
            first=WEEK,
            last=D(2026, 12, 7),
            tz=UTC,
            today=D(2026, 12, 8),
        )

    def test_plans_on_a_day_with_two_sessions(self):
        out = tr.today_plan(self.store, self.fp, D(2026, 12, 1))
        # Neither is hard or long: the run is `plan`.
        self.assertEqual((out["workout_key"], out["sport"], out["link_status"]), ("20261201-run", "run", "done"))
        self.assertEqual(
            out["plans"],
            [
                {
                    "workout_key": "20261201-run",
                    "role": "easy",
                    "sport": "run",
                    "planned_km": 8.0,
                    "planned_min": 48,
                    "link_status": "done",
                },
                {
                    "workout_key": "20261201-swim",
                    "role": "easy",
                    "sport": "swim",
                    "planned_km": 1.5,
                    "planned_min": 35,
                    "link_status": "done",
                },
            ],
        )
        self.assertEqual(
            list(out)[:9],
            [
                "workout_key",
                "date",
                "role",
                "sport",
                "planned_km",
                "planned_min",
                "link_status",
                "feedback_due",
                "feedback_for",
            ],
        )
        # The brick day: both hard, the first (by key) is `plan`.
        brick = tr.today_plan(self.store, self.fp, D(2026, 12, 5))
        self.assertEqual(brick["workout_key"], "20261205-bike")
        self.assertEqual([p["workout_key"] for p in brick["plans"]], ["20261205-bike", "20261205-brick"])

    def test_the_hard_session_wins_over_the_run(self):
        self.assertEqual(
            tr.main_session([{"sport": "run", "role": "easy"}, {"sport": "swim", "role": "x", "hard_or_long": True}])[
                "sport"
            ],
            "swim",
        )
        self.assertEqual(
            tr.main_session([{"sport": "swim", "role": "easy"}, {"sport": "bike", "role": "easy"}])["sport"], "swim"
        )
        self.assertIsNone(tr.main_session([]))

    def test_one_session_has_no_plans(self):
        out = tr.today_plan(self.store, self.fp, D(2026, 12, 2))
        self.assertNotIn("plans", out)
        self.assertEqual((out["sport"], out["link_status"]), ("bike", "done"))
        self.assertNotIn("plans", tr.today_plan(self.store, self.fp, D(2026, 12, 4)))  # a rest day

    def test_feedback_for_bike_swim_and_brick_keys(self):
        out = tr.today_plan(self.store, self.fp, D(2026, 12, 6))
        self.assertEqual((out["feedback_due"], out["feedback_for"]), (True, "20261205-brick"))
        self.store.save_feedback(self.pid, "20261205-brick", 5, 0, "none", False)
        self.assertEqual(tr.today_plan(self.store, self.fp, D(2026, 12, 6))["feedback_for"], "20261205-bike")
        self.assertEqual(tr.today_plan(self.store, self.fp, D(2026, 12, 3))["feedback_for"], "20261203-swim")

    def test_log_feedback_takes_the_new_slots(self):
        self.store.meta[ps.META_ACCOUNT] = self.fp
        svc = pt.PlanService(lambda: None, lambda: self.store, lambda: D(2026, 12, 6))
        for key in ("20261201-swim", "20261202-bike", "20261205-brick"):
            out = json.loads(svc.feedback(workout_key=key, rpe=4, pain=0, pain_location="none", sharp=False))
            self.assertEqual((out["stored"], out["workout_key"]), (True, key))

    def test_week_counts_by_sport(self):
        out = tr.week_counts(self.store, self.fp, WEEK)
        self.assertEqual(
            {k: out[k] for k in ("planned", "done", "partial", "missed", "open")},
            {"planned": 7, "done": 5, "partial": 1, "missed": 1, "open": 0},
        )
        self.assertEqual(list(out["by_sport"]), ["swim", "bike", "run"])
        self.assertEqual(
            out["by_sport"]["swim"],
            {"planned": 2, "done": 1, "partial": 1, "replaced": 0, "missed": 0, "open": 0, "moved": 0},
        )
        self.assertEqual(out["by_sport"]["run"]["planned"], 3)
        self.assertEqual(out["by_sport"]["run"]["missed"], 1)

    def test_calendar_workouts_of_every_sport_are_the_plans(self):
        for n, key in enumerate(("20261201-swim", "20261202-bike", "20261205-brick")):
            row = dict(self.store.workout_rows[(self.pid, key)], garmin_workout_id=9100 + n, state="scheduled")
            self.store.workout_rows[(self.pid, key)] = row
        out = tr.ours_by_garmin_id(self.store, self.fp, [9100, 9101, 9102, 1])
        self.assertEqual(
            {k: v["workout_key"] for k, v in out.items()},
            {9100: "20261201-swim", 9101: "20261202-bike", 9102: "20261205-brick"},
        )


class SingleSport(unittest.TestCase):
    def test_a_run_plan_has_no_plans_and_no_by_sport(self):
        store, fp, _ = stored_plan([ses("20261201-run", "easy", 8.0, 48), ses("20261203-run", "long", 16.0, 100)])
        tr.refresh_links(
            store, fp, D(2026, 12, 1), [act(1, "2026-12-01", "running", 48, 8.0)], [], tz=UTC, today=D(2026, 12, 1)
        )
        self.assertEqual(
            tr.today_plan(store, fp, D(2026, 12, 1)),
            {
                "workout_key": "20261201-run",
                "date": "2026-12-01",
                "role": "easy",
                "sport": "run",
                "planned_km": 8.0,
                "planned_min": 48,
                "link_status": "done",
                "feedback_due": True,
                "feedback_for": "20261201-run",
            },
        )
        self.assertNotIn("by_sport", tr.week_counts(store, fp, WEEK))

    def test_a_swim_plan_has_no_by_sport(self):
        store, fp, _ = stored_plan([ses("20261201-swim", "easy", 1.5, 35, "swim")])
        self.assertNotIn("by_sport", tr.week_counts(store, fp, WEEK))


class Weekly(unittest.TestCase):
    COUNTS = {"planned": 7, "done": 5, "partial": 1, "missed": 1, "replaced": 0, "moved": 0, "open": 0}

    def test_plan_counts_out(self):
        by_sport = {"swim": dict(self.COUNTS, planned=2, done=1, extra=9), "run": dict(self.COUNTS, planned=3, done=2)}
        out = ws.plan_counts_out(dict(self.COUNTS, by_sport=by_sport, junk=1))
        self.assertEqual(list(out), list(ws._PLAN_COUNT_KEYS) + ["by_sport"])
        self.assertNotIn("extra", out["by_sport"]["swim"])
        self.assertEqual(ws.plan_counts_out(dict(self.COUNTS)), {k: self.COUNTS[k] for k in ws._PLAN_COUNT_KEYS})

    def test_text(self):
        line = self.render(
            dict(
                self.COUNTS,
                by_sport={
                    "swim": dict(self.COUNTS, planned=2, done=1),
                    "bike": dict(self.COUNTS, planned=2, done=2),
                    "run": dict(self.COUNTS, planned=3, done=2),
                },
            )
        )
        self.assertIn(
            "Training plan: 5 of 7 sessions done, 1 partly done, 1 missed (swim 1 of 2, bike 2 of 2, run 2 of 3)", line
        )
        self.assertIn(
            "Training plan: 5 of 7 sessions done, 1 partly done, 1 missed\n", self.render(dict(self.COUNTS)) + "\n"
        )

    @staticmethod
    def render(counts):
        import test_weekly_status as tws

        status = dict(tws.build(), training_plan=counts)
        return ws.render_text(status, "markdown")


class Daily(unittest.TestCase):
    """get_daily_status with the real plan_tracking on a MemoryPlanStore (the daily test fixture's day)."""

    def setUp(self):
        import daily_status as ds

        self.ds = ds
        self._log = (ds.log.handlers[:], ds.log.propagate)
        ds.log.handlers, ds.log.propagate = [logging.NullHandler()], False

    def tearDown(self):
        for thread in threading.enumerate():
            if thread.name == "plan-status":
                thread.join(5)
        self.ds.log.handlers, self.ds.log.propagate = self._log
        tr.configure(None)

    def build(self, sessions, swim_today=False):
        import test_daily_status as tds

        store, fp, pid = stored_plan(
            sessions, start=D(2026, 3, 16), activated=dt.datetime(2026, 3, 1, tzinfo=UTC), profile=str(tds.PROFILE)
        )
        store.workout_rows[(pid, "20260318-swim")] = {
            "plan_id": pid,
            "workout_key": "20260318-swim",
            "version": 1,
            "date_local": D(2026, 3, 18),
            "role": "easy",
            "dto_hash": "0" * 64,
            "state": "scheduled",
            "garmin_workout_id": tds.SWIM_ID,
            "garmin_schedule_id": 78,
            "state_changed_at": dt.datetime(2026, 3, 1, tzinfo=UTC),
            "linked_activity_id": None,
            "link_status": None,
            "link_checked_at": None,
        }
        tr.configure(lambda: store)
        client = tds.plan_client()
        if swim_today:  # the fixture's technique swim moved to today
            for item in client.data["schedule"]["data"]["workoutScheduleSummariesScalar"]:
                if item.get("workoutId") == tds.SWIM_ID:
                    item["scheduleDate"] = tds.DAY
        with mock.patch.dict("sys.modules", {"plan_tracking": tr}):
            return tds.build(client, text_format="markdown"), tds

    def test_two_sessions_today(self):
        out, tds = self.build(
            [
                ses("20260317-bike", "easy", 0.0, 60),
                ses("20260318-swim", "easy", 1.5, 35, "swim"),
                ses("20260318-run", "long", 16.0, 100, hard=True),
            ]
        )
        plan = out["plan"]
        self.assertEqual((plan["workout_key"], plan["sport"], plan["link_status"]), ("20260318-run", "run", "partial"))
        self.assertEqual([p["workout_key"] for p in plan["plans"]], ["20260318-run", "20260318-swim"])
        self.assertEqual(plan["feedback_for"], "20260318-run")  # today's 6.9 km run, 46 min
        self.assertIn(
            "Plan: long run 16 km 100 min (partly done); easy swim 1500 m 35 min; feedback due (effort and pain)",
            out["text"],
        )

    def test_one_session_today_is_as_before(self):
        out, _ = self.build([ses("20260318-run", "easy", 8.0, 50)])
        self.assertNotIn("plans", out["plan"])
        self.assertIn("Plan: easy run 8 km 50 min", out["text"])

    def test_a_swim_calendar_workout_is_the_plans(self):
        out, tds = self.build(
            [ses("20260318-swim", "easy", 1.5, 35, "swim"), ses("20260318-run", "easy", 8.0, 50)], swim_today=True
        )
        swims = [w for w in out["today"] if w.get("plan")]
        self.assertEqual(len(swims), 1)
        self.assertEqual(swims[0]["plan"], {"workout_key": "20260318-swim", "role": "easy"})


if __name__ == "__main__":
    unittest.main()
