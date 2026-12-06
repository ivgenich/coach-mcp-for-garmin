"""Multisport plans end to end (rules v4, 1.2.0): the golden plans G13-G16 as plan_multi builds them, through the
stores' sessions-per-day check, the Garmin writes (plan_writes on a fake Garmin), the workout DTOs and upstream's
checks (plan_dto) and tracking (plan_tracking: links, the daily `plans` and the weekly `by_sport`). Each module has
its own tests on hand-made sessions; these feed them what the engine really builds. Synthetic plans and
activities only. Standard library only (the DTO checks need upstream garmin_mcp and skip without it).
"""

from __future__ import annotations

import collections
import datetime as dt
import functools
import importlib.util
import types
import unittest

import mcp2_compat
import plan_dto
import plan_engine as pe
import plan_store as ps
import plan_tracking as tr
import plan_writes as pw
import test_plan_multi as tpm
import test_plan_writes as tpw

mcp2_compat.register_finder()
HAVE_UPSTREAM = importlib.util.find_spec("garmin_mcp") is not None and mcp2_compat._mcp_major() == "2"
UPSTREAM_SKIP = "needs upstream garmin_mcp on mcp 2.x"
UTC = dt.timezone.utc
D = dt.date
NAMES = ("G13", "G14", "G15", "G16")  # G16 (1.2): a B race session and an override
SLOT_SPORT = {"swim": "swim", "bike": "bike", "run": "run", "brick": "run"}
SPORT_TYPE = {"swim": "swimming", "bike": "cycling", "run": "running"}


@functools.lru_cache(maxsize=None)
def built(name):
    """(the plan with "_check", its JSON answer) of a golden multisport plan; read-only for the tests."""
    plan = tpm.build(name)
    return plan, pe.plan_answer(plan)


def answer(name):
    return built(name)[1]


def sessions(plan):
    return [s for w in plan["weeks"] for s in w["sessions"]]


def slot(key):
    return key.split("~")[0][9:]


def all_ops(name, today=None):
    plan = answer(name)
    return pw.commit_ops(
        plan, [], today=today or tpm.TODAY, days=400, tag="abcd1234", plan_id="0" * 32, fixed_hard=(), lt_speed=None
    )["ops"]


class DaySessions(unittest.TestCase):
    def test_every_day_passes_the_stores_check(self):
        for name in NAMES:
            with self.subTest(plan=name):
                plan = answer(name)
                self.assertEqual(ps.day_session_problems(plan), [])
                ps.check_day_sessions(plan)
                days = collections.Counter(s["date"] for s in sessions(plan))
                self.assertGreater(sum(1 for n in days.values() if n == 2), 10)  # real two-session days
                self.assertLessEqual(max(days.values()), 2)

    def test_the_store_keeps_each_plan(self):
        for name in NAMES:
            with self.subTest(plan=name):
                store = ps.MemoryPlanStore()
                plan = answer(name)
                fp = store.account_fp("123456")
                pid, version, _ = store.save_preview(
                    fp, None, D.fromisoformat(plan["race"]["date"]), 4, plan["inputs"], plan, plan["content_hash"]
                )
                self.assertEqual(version, 1)
                self.assertEqual(store.get_plan(fp, pid)["status"], "draft")


class Writes(unittest.TestCase):
    def test_the_written_sports(self):
        self.assertEqual(pw.written_sports(answer("G13")), ("swim", "bike", "run"))
        self.assertEqual(pw.written_sports(answer("G14")), ("bike", "run"))
        self.assertEqual(pw.written_sports(answer("G15")), ("swim", "bike", "run"))
        self.assertEqual(pw.written_sports(answer("G16")), ("swim", "bike", "run"))

    def test_a_triathlons_race_is_one_tri_session_and_never_a_workout(self):
        for name in NAMES:
            with self.subTest(plan=name):
                races = [s for s in sessions(answer(name)) if s["role"] == "race"]
                self.assertEqual([(s["key"][9:], s["sport"]) for s in races], [("race", "tri")])
                self.assertEqual(tr.session_sport(races[0], races[0]["key"]), tr.TRI)
                self.assertFalse(any(slot(o["key"]) == "race" for o in all_ops(name)))

    def test_every_session_of_a_written_sport_is_offered_once(self):
        for name in NAMES:
            with self.subTest(plan=name):
                plan = answer(name)
                sports = pw.written_sports(plan)
                ops = all_ops(name)
                want = [
                    s["key"]
                    for s in sessions(plan)
                    if s.get("steps")
                    and s["role"] not in ("race", "b_race")
                    and plan_dto.session_sport(s) in sports
                    and s["date"] >= tpm.TODAY.isoformat()
                ]
                self.assertEqual(sorted(o["key"] for o in ops), sorted(want))
                self.assertEqual(len({o["key"] for o in ops}), len(ops))
                self.assertTrue(all(o["op"] == "create" for o in ops))
                self.assertEqual({SLOT_SPORT[slot(o["key"])] for o in ops}, set(sports))
                for o in ops:  # the DTO's sport is its slot's (a brick run is a running workout)
                    self.assertEqual(o["dto"]["sportType"]["sportTypeKey"], SPORT_TYPE[SLOT_SPORT[slot(o["key"])]])

    def test_g14_writes_no_swim(self):
        self.assertFalse(any(slot(o["key"]) == "swim" for o in all_ops("G14")))

    def test_a_days_writes_go_swim_then_ride_then_run(self):
        for name in NAMES:
            with self.subTest(plan=name):
                by_day = collections.defaultdict(list)
                for o in all_ops(name):
                    by_day[o["date"]].append(slot(o["key"]))
                self.assertEqual(list(by_day), sorted(by_day))  # the days in order
                for day, slots in by_day.items():
                    ranks = [pw.WRITE_ORDER[s] for s in slots]
                    self.assertEqual(ranks, sorted(ranks), day)
                bricks = [slots for slots in by_day.values() if "brick" in slots]
                self.assertTrue(bricks)
                self.assertTrue(all(slots == ["bike", "brick"] for slots in bricks), bricks)


class WritesOnGarmin(tpw.Base):
    """G13's brick weekend written to a fake Garmin with the write service: a day's swim, then its ride, then its
    run (a brick run after its ride), each uploaded and scheduled before the next."""

    def setUp(self):
        super().setUp()
        self.day = D(2028, 1, 5)  # Wednesday of G13's first brick week
        self.clock.now = dt.datetime(2028, 1, 5, 7, 0, tzinfo=UTC)
        self.svc = self.service()

    def test_the_brick_week_is_written_in_order(self):
        plan = answer("G13")
        pid, version, _ = self.store.save_preview(
            self.fp, None, D(2028, 3, 12), 4, plan["inputs"], plan, plan["content_hash"]
        )
        snap = types.SimpleNamespace(fixed=(), lt_speed_mps=None)
        commit = pw.commit_section(
            self.store, plan, snap, {"plan_id": pid, "version": version}, self.day, 5, tpw.PROFILE
        )
        want = [
            "20280105-bike",
            "20280105-run",
            "20280106-swim",
            "20280106-run",
            "20280108-bike",
            "20280108-brick",
            "20280109-run",
        ]
        self.assertEqual([o["key"] for o in commit["ops"]], want)
        written = []
        for _ in range(4):
            out = self.commit(pid, commit["token"])
            written += [w["key"] for w in out.get("written") or []]
            if out["status"] != "partial":
                break
        self.assertEqual(out["status"], "done", out)
        self.assertEqual(written, want)
        created = [self.garmin.library[w]["dto"]["sportType"]["sportTypeKey"] for w in sorted(self.garmin.library)]
        self.assertEqual(created, ["cycling", "running", "swimming", "running", "cycling", "running", "running"])
        self.assertEqual([c[1].split("/")[1] for c in self.garmin.writes()], ["workout", "schedule"] * 7)
        self.assertEqual(
            sorted((e["scheduleDate"], e["workoutType"]) for e in self.garmin.calendar),
            sorted((k[:4] + "-" + k[4:6] + "-" + k[6:8], SPORT_TYPE[SLOT_SPORT[slot(k)]]) for k in want),
        )
        self.assertEqual({r["state"] for r in self.rows(pid).values()}, {"scheduled"})


@unittest.skipUnless(HAVE_UPSTREAM, UPSTREAM_SKIP)
class Dtos(unittest.TestCase):
    def test_upstreams_checks_and_the_daily_classifier_agree(self):
        for name in NAMES:
            with self.subTest(plan=name):
                snap = tpm.GOLDEN[name]["snapshot"]
                checks = plan_dto.check_plan(answer(name), snap.lt_speed_mps, snap.ftp_w)
                self.assertEqual(
                    [(c["id"], c["ok"]) for c in checks], [("dto_valid", True), ("cross_engine", True)], checks
                )

    def test_a_brick_run_is_hard_or_long_where_the_classifier_says_so(self):
        for name in NAMES:
            with self.subTest(plan=name):
                snap = tpm.GOLDEN[name]["snapshot"]
                athlete = {"lt_speed_mps": snap.lt_speed_mps, "lt_hr": None, "ftp_w": snap.ftp_w}
                bricks = [(s, d) for s, d in plan_dto.session_dtos(answer(name)) if s["key"].endswith("-brick")]
                self.assertTrue(bricks)
                for s, d in bricks:
                    c = plan_dto.classify(d, athlete) or {}
                    self.assertEqual(bool(c.get("hard") or c.get("long")), bool(s["hard_or_long"]), s["key"])
                    self.assertEqual(d["workoutName"], "Coach Brick run")
                # the brick's day is a hard day: its ride is the long one
                rides = {s["date"]: s for s in sessions(answer(name)) if s["key"].endswith("-bike")}
                self.assertTrue(
                    all(rides[s["date"]]["role"] == "long" and rides[s["date"]]["hard_or_long"] for s, _d in bricks)
                )


def act(aid, day, type_key, minutes, km=None, hour=7):
    out = {
        "activityId": aid,
        "activityType": {"typeKey": type_key},
        "startTimeLocal": f"{day} {hour:02d}:00:00",
        "duration": minutes * 60.0,
    }
    if km is not None:
        out["distance"] = km * 1000.0
    return out


BRICK_WEEK = D(2028, 1, 3)
RACE_WEEK = D(2028, 3, 6)
# G13's first brick week (Monday 2028-01-03): the sweet-spot ride and a short swim on Tuesday, an easy run (no
# ride) on Wednesday, an easy run (no swim) on Thursday, the long ride and its brick run on Saturday, Sunday's
# long run not done; and the race as Garmin's multisport activity
ACTIVITIES = [
    act(1001, "2028-01-04", "virtual_ride", 60, hour=7),
    act(1002, "2028-01-04", "lap_swimming", 25, 1.0, hour=18),
    act(1003, "2028-01-05", "running", 54, 8.0),
    act(1004, "2028-01-06", "running", 54, 8.0),
    act(1005, "2028-01-08", "road_biking", 122, 55.0, hour=8),
    act(1006, "2028-01-08", "running", 16, 2.3, hour=10),
    act(1100, "2028-03-12", "multi_sport", 95, 25.8, hour=8),
]


class Tracking(unittest.TestCase):
    def setUp(self):
        plan = answer("G13")
        self.clock = tpw.Clock(dt.datetime(2027, 11, 24, 6, 0, tzinfo=UTC))
        self.store = ps.MemoryPlanStore(clock=self.clock)
        self.fp = self.store.account_fp("123456")
        self.pid, _, _ = self.store.save_preview(
            self.fp, None, D(2028, 3, 12), 4, plan["inputs"], plan, plan["content_hash"]
        )
        self.store.move_plan(self.pid, "active")
        for first, last, today in (
            (BRICK_WEEK, D(2028, 1, 10), D(2028, 1, 12)),
            (RACE_WEEK, D(2028, 3, 13), D(2028, 3, 14)),
        ):
            self.clock.now = dt.datetime(today.year, today.month, today.day, 9, 0, tzinfo=UTC)
            tr.refresh_links(self.store, self.fp, last, ACTIVITIES, [], first=first, last=last, tz=UTC, today=today)

    def links(self):
        return {
            r["workout_key"]: r["link_status"]
            for r in self.store.write_rows(self.pid)
            if r.get("link_status") is not None
        }

    def test_each_session_is_matched_with_its_own_sport(self):
        links = self.links()
        self.assertEqual(
            {k: v for k, v in links.items() if k.startswith("202801")},
            {
                "20280104-bike": "done",
                "20280104-swim": "partial",
                "20280105-run": "done",
                "20280105-bike": "missed",
                "20280106-run": "done",
                "20280106-swim": "missed",
                "20280108-bike": "done",
                "20280108-brick": "done",
                "20280109-run": "missed",
            },
        )
        self.assertEqual(links["20280312-race"], "done")
        linked = {r["workout_key"]: r["linked_activity_id"] for r in self.store.write_rows(self.pid)}
        self.assertEqual(
            (linked["20280108-bike"], linked["20280108-brick"], linked["20280312-race"]), (1005, 1006, 1100)
        )

    def test_the_daily_plans_on_two_session_days(self):
        brick = tr.today_plan(self.store, self.fp, D(2028, 1, 8))
        self.assertEqual((brick["workout_key"], brick["sport"], brick["role"]), ("20280108-bike", "bike", "long"))
        self.assertEqual(
            [(p["workout_key"], p["sport"], p["role"], p["link_status"]) for p in brick["plans"]],
            [("20280108-bike", "bike", "long", "done"), ("20280108-brick", "run", "easy", "done")],
        )
        tuesday = tr.today_plan(self.store, self.fp, D(2028, 1, 4))
        self.assertEqual(tuesday["workout_key"], "20280104-bike")  # the sweet-spot ride, hard, not the swim
        self.assertEqual(
            [(p["workout_key"], p["sport"], p["link_status"]) for p in tuesday["plans"]],
            [("20280104-bike", "bike", "done"), ("20280104-swim", "swim", "partial")],
        )
        thursday = tr.today_plan(self.store, self.fp, D(2028, 1, 6))
        self.assertEqual(
            [(p["workout_key"], p["sport"], p["link_status"]) for p in thursday["plans"]],
            [("20280106-run", "run", "done"), ("20280106-swim", "swim", "missed")],
        )
        sunday = tr.today_plan(self.store, self.fp, D(2028, 1, 9))
        self.assertEqual(
            (sunday["workout_key"], sunday["role"], sunday["link_status"]), ("20280109-run", "long", "missed")
        )
        self.assertNotIn("plans", sunday)
        race = tr.today_plan(self.store, self.fp, D(2028, 3, 12))
        self.assertEqual((race["workout_key"], race["sport"], race["link_status"]), ("20280312-race", "tri", "done"))
        self.assertNotIn("plans", race)

    def test_the_weekly_counts_by_sport(self):
        week = tr.week_counts(self.store, self.fp, BRICK_WEEK)
        self.assertEqual(
            {k: week[k] for k in ("planned", "done", "partial", "missed", "open")},
            {"planned": 9, "done": 5, "partial": 1, "missed": 3, "open": 0},
        )
        self.assertEqual(list(week["by_sport"]), ["swim", "bike", "run"])
        self.assertEqual(
            {s: (c["planned"], c["done"], c["partial"], c["missed"]) for s, c in week["by_sport"].items()},
            {"swim": (2, 0, 1, 1), "bike": (3, 2, 0, 1), "run": (4, 3, 0, 1)},
        )
        race = tr.week_counts(self.store, self.fp, RACE_WEEK)
        self.assertEqual(list(race["by_sport"]), ["swim", "bike", "run", "tri"])
        self.assertEqual(race["by_sport"]["tri"]["done"], 1)
        self.assertEqual(race["by_sport"]["run"]["missed"], 3)


if __name__ == "__main__":
    unittest.main()
