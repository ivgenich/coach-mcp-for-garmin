"""Multi-day plan simulations (test_deep_plan_days.Sim) for three defects an independent review proved:

1. a stored workout row whose key the store does not take (plan_store.key_ok): plan_cancel and --plan-cleanup
   never crash on it (counted as failed, the rest goes on) and never log the key.
2. a swap override and then a rebuild without it: a commit never deletes or replaces today's workout, and a
   version with one session key twice fails one_run_per_day (no commit token).
3. the plan read before the user's confirmation is read again under the plan's lock: a plan stopped, or a new
   version stored, while the confirmation waited writes nothing.

    cd ext && REQUIRE_UPSTREAM=1 python -B -m unittest discover -s tests -t tests -p test_deep_plan_upgrade.py -v
"""

from __future__ import annotations

import asyncio
import collections
import datetime as dt
import json
import unittest

import plan_activate as pa
import test_deep_plan_days as T

INPUTS = {"race_date": "2028-02-25", "goal_time": "3:52:00"}


def run(coro):
    return asyncio.run(coro)


def bad_keys(store, pid):
    """Give every stored workout row of plan `pid` a key the store does not take ("bad-01", ...)."""
    rows = [x for x in store.workout_rows if x[0] == pid]
    for n, (p, k) in enumerate(rows, start=1):
        row = store.workout_rows.pop((p, k))
        store.workout_rows[(p, f"bad-{n:02d}")] = {**row, "workout_key": f"bad-{n:02d}"}
    return len(rows)


class Days(unittest.TestCase):
    """test_deep_plan_days.PlanDays' setup without its scenarios (they run in their own module)."""

    setUp = T.PlanDays.setUp
    sim = T.PlanDays.sim


@unittest.skipUnless(T.HAVE_UPSTREAM, T.NEEDS)
class UnexpectedKeys(Days):
    def test_cancel_and_cleanup_do_not_crash(self):
        sim = self.sim("unexpected keys", inputs=dict(INPUTS), history_until=dt.date(2028, 1, 16))
        sim.morning(dt.date(2028, 1, 17))
        sim.run_session(dt.date(2028, 1, 17)) if any(s["date"] == "2028-01-17" for s in sim.sessions()) else None
        self.assertGreater(bad_keys(sim.store, sim.pid), 0)
        sim.at(dt.date(2028, 1, 18), 9)
        out = json.loads(run(sim.writes.cancel(plan_id=sim.pid)))
        token = out["cancel"]["token"]
        with self.assertLogs("garmin_ext.plans", "WARNING") as logs:
            res = json.loads(run(sim.writes.cancel(plan_id=sim.pid, cancel_token=token)))
        self.assertEqual(res["status"], "partial", res)
        self.assertTrue(res.get("failed"), res)
        self.assertNotIn("bad-", " ".join(logs.output), "the key never reaches the log")
        self.assertEqual(sim.store.get_plan(sim.fp, sim.pid)["status"], "active", "not cancelled with workouts left")
        with self.assertLogs("garmin_ext.plans", "WARNING"):
            counts = T.pw.cleanup(sim.store, sim.garmin, sim.today(), dry_run=False, sleep=sim._sleep, join_s=10.0)
        self.assertGreater(counts["failed"], 0)


@unittest.skipUnless(T.HAVE_UPSTREAM, T.NEEDS)
class SwapThenRebuild(Days):
    def test_todays_workout_survives_a_rebuild_after_a_swap(self):
        sim = self.sim("swap then rebuild", inputs=dict(INPUTS), history_until=dt.date(2028, 1, 16))
        sim.at(dt.date(2028, 1, 17), 7)
        sim.preview()
        week = [s for s in sim.sessions() if "2028-01-18" <= s["date"] <= "2028-01-23"]
        a, b = week[0], week[-1]
        self.assertEqual(a["date"], "2028-01-18")
        sim.inputs["overrides"] = json.dumps([{"kind": "swap", "date": a["date"], "date_b": b["date"]}])
        out = sim.preview()
        self.assertTrue(out["overrides"]["applied"], out["overrides"])
        sim.at(dt.date(2028, 1, 17), 7, 10)
        sim.commit(out)
        # The next morning the override is gone: the rebuilt plan keeps today's stored (moved) session.
        sim.at(dt.date(2028, 1, 18), 7)
        sim.inputs.pop("overrides")
        today_before = [e["workoutId"] for e in sim.garmin.ours_entries() if e["scheduleDate"] == "2028-01-18"]
        self.assertEqual(len(today_before), 1)
        text = run(sim.plans.preview(plan_id=sim.pid, commit_days=7, **sim.inputs))
        out = json.loads(text)
        keys = collections.Counter(s["key"] for s in sim.sessions())
        dups = [k for k, n in keys.items() if n > 1]
        ops = (out.get("commit") or {}).get("ops") or []
        self.assertEqual([o for o in ops if o["date"] <= "2028-01-18"], [], "nothing on today or earlier")
        if dups:
            self.assertFalse(out["invariants"]["ok"])
            failed = {i["id"]: i["detail"] for i in out["invariants"]["failed"]}
            self.assertIn("one_run_per_day", failed)
            self.assertIn(f"key {dups[0]}", failed["one_run_per_day"])
            self.assertIsNone(out["commit"].get("token"), "no commit token with a key twice in the version")
        elif out["commit"].get("token"):
            sim.at(dt.date(2028, 1, 18), 7, 10)
            run(sim.writes.commit(plan_id=sim.pid, commit_token=out["commit"]["token"]))
        today_after = [e["workoutId"] for e in sim.garmin.ours_entries() if e["scheduleDate"] == "2028-01-18"]
        self.assertEqual(today_after, today_before, "today's workout stays")

    def test_commit_ops_never_touch_a_row_of_today_whose_key_moved(self):
        import plan_writes as pw
        import test_plan_writes as tpw

        today = tpw.TODAY
        key = T.pt.pe.session_key(today + dt.timedelta(days=5))
        later = today + dt.timedelta(days=5)
        plan = {"weeks": [{"week": 1, "start": today.isoformat(), "sessions": [tpw.session(key, later)]}]}
        row = {
            "workout_key": key,
            "date_local": today,
            "role": "long",
            "dto_hash": "0" * 64,
            "state": "scheduled",
            "garmin_workout_id": 11,
            "garmin_schedule_id": 12,
            "linked_activity_id": None,
        }
        ops = pw.commit_ops(plan, [row], today=today, days=7, tag="t", plan_id="0" * 32, fixed_hard=[], lt_speed=None)[
            "ops"
        ]
        self.assertEqual([o for o in ops if o["date"] <= today.isoformat()], [])
        self.assertEqual(ops, [], "the session cannot take the key from today's workout")


@unittest.skipUnless(T.HAVE_UPSTREAM, T.NEEDS)
class ConfirmRace(Days):
    def test_a_plan_stopped_during_the_confirmation_writes_nothing(self):
        sim = self.sim("stop during confirm", inputs=dict(INPUTS), history_until=dt.date(2028, 1, 16))
        sim.at(dt.date(2028, 1, 17), 7)
        out = sim.preview()
        svc = pa.ActivateService(lambda: sim.store, sim.today)
        self.assertEqual(json.loads(svc.activate(sim.pid, out["stored"]["version"], "start"))["status"], "active")
        orig = sim._confirm

        async def confirm(ctx, **summary):
            self.assertEqual(json.loads(svc.activate(sim.pid, 0, "stop"))["status"], "draft")
            return await orig(ctx, **summary)

        sim.writes._confirm = confirm
        n = len(sim.garmin.log)
        res = json.loads(run(sim.writes.commit(plan_id=sim.pid, commit_token=out["commit"]["token"])))
        self.assertEqual((res["status"], res["reason"]), ("refused", "plan_changed"), res)
        self.assertEqual(sim.garmin.log[n:], [], "no Garmin write")
        self.assertEqual(sim.store.get_plan(sim.fp, sim.pid)["status"], "draft")
        self.assertEqual(sim.store.links(sim.pid), [])

    def test_a_new_version_stored_during_the_confirmation_writes_nothing(self):
        sim = self.sim("version during confirm", inputs=dict(INPUTS), history_until=dt.date(2028, 1, 16))
        sim.at(dt.date(2028, 1, 17), 7)
        out = sim.preview()
        orig = sim._confirm
        stored = {}

        async def confirm(ctx, **summary):
            text = await sim.plans.preview(
                plan_id=sim.pid, commit_days=7, blocked_dates="2028-01-19,2028-01-22", **INPUTS
            )
            stored.update(json.loads(text)["stored"])
            return await orig(ctx, **summary)

        sim.writes._confirm = confirm
        n = len(sim.garmin.log)
        res = json.loads(run(sim.writes.commit(plan_id=sim.pid, commit_token=out["commit"]["token"])))
        self.assertEqual(stored.get("version"), 2)
        self.assertEqual((res["status"], res["reason"]), ("refused", "plan_changed"), res)
        self.assertEqual(sim.garmin.log[n:], [])
        self.assertEqual(sim.garmin.ours_entries(), [])

    def test_a_new_version_stored_during_a_cancel_confirmation_deletes_nothing(self):
        sim = self.sim("version during cancel", inputs=dict(INPUTS), history_until=dt.date(2028, 1, 16))
        sim.morning(dt.date(2028, 1, 17))
        sim.at(dt.date(2028, 1, 17), 9)
        token = json.loads(run(sim.writes.cancel(plan_id=sim.pid)))["cancel"]["token"]
        orig = sim._confirm

        async def confirm(ctx, **summary):
            await sim.plans.preview(plan_id=sim.pid, commit_days=7, blocked_dates="2028-01-21", **INPUTS)
            return await orig(ctx, **summary)

        sim.writes._confirm = confirm
        entries = sim.garmin.ours_entries()
        n = len(sim.garmin.log)
        res = json.loads(run(sim.writes.cancel(plan_id=sim.pid, cancel_token=token)))
        self.assertEqual((res["status"], res["reason"]), ("refused", "plan_changed"), res)
        self.assertEqual(sim.garmin.log[n:], [])
        self.assertEqual(sim.garmin.ours_entries(), entries)
        self.assertEqual(sim.store.get_plan(sim.fp, sim.pid)["status"], "active")


if __name__ == "__main__":
    unittest.main()
