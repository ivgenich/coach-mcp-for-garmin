"""plan_writes: plan_commit, plan_cancel, the tokens and the write helper on a fake Garmin and MemoryPlanStore.

Standard library only. A fake write that "hangs" blocks on an Event; every test releases it and joins the
helper's threads in its cleanup, so no thread outlives the test (ci-unittest fails on leaked threads).
"""

from __future__ import annotations

import asyncio
import copy
import datetime as dt
import io
import json
import re
import threading
import types
import unittest

import garmin_paths
import plan_dto
import plan_engine as pe
import plan_store as ps
import plan_writes as pw

TODAY = dt.date(2026, 12, 1)
BLOCKED_JOIN_S = 0.3  # the wait for a write that blocks on purpose (FakeGarmin's "block" fault)
PROFILE = 123456
T0 = dt.datetime(2026, 12, 1, 7, 0, tzinfo=dt.timezone.utc)


class GarminConnectTooManyRequestsError(Exception):
    __module__ = "garminconnect.exceptions"


class ConnectTimeout(Exception):
    """Same class name as requests' (classify reads the names in the MRO)."""


class ReadTimeout(Exception):
    pass


class Resp:
    def __init__(self, payload):
        self.status_code = 200
        self._payload = payload

    def json(self):
        return copy.deepcopy(self._payload)


def session(key, day, role="easy", km=8.0, hard=False):
    steps = [{"type": "interval", "distance_m": km * 1000, "speed_mps": [2.7, 3.1]}]
    if role == "threshold":
        steps = [
            {"type": "warmup", "distance_m": 2000, "speed_mps": [2.7, 3.1]},
            {"type": "interval", "distance_m": 6000, "speed_mps": [3.9, 4.1]},
            {"type": "cooldown", "distance_m": 2000, "speed_mps": [2.7, 3.1]},
        ]
    return {
        "key": key,
        "date": day.isoformat(),
        "role": role,
        "km": km,
        "minutes": int(km * 6),
        "hard_or_long": hard,
        "steps": steps,
    }


def plan_answer(sessions, content="a"):
    return {"weeks": [{"sessions": sessions}], "invariants": {"ok": True}, "content_hash": (content * 64)[:64]}


def default_sessions():
    d = TODAY
    return [
        session("20261202-run", d + dt.timedelta(days=1)),
        session("20261203-run", d + dt.timedelta(days=2), role="threshold", km=10.0, hard=True),
        session("20261205-run", d + dt.timedelta(days=4)),
    ]


def sport_key(workout):
    """The calendar's workoutType of a library workout: its DTO's sport (running for one without a DTO)."""
    return ((workout.get("dto") or {}).get("sportType") or {}).get("sportTypeKey") or "running"


class FakeRaw:
    """garminconnect's Client: post/delete with scripted faults."""

    def __init__(self, garmin):
        self.g = garmin

    def _fault(self, kind):
        queue = self.g.faults.get(kind) or []
        if queue:
            fault = queue.pop(0)
            if isinstance(fault, BaseException):
                raise fault
            if fault == "block":
                self.g.blocked.wait(10)
                return "late"
        return None

    def post(self, domain, path, json=None, timeout=None, **kwargs):
        assert domain == "connectapi" and timeout is not None
        garmin_paths.check_garmin_request("POST", path, {"json": json})
        self.g.calls.append(("POST", path))
        if path == "workout-service/workout":
            self._fault("create")
            with self.g.lock:
                wid = self.g.next_id()
                self.g.library[wid] = {
                    "workoutId": wid,
                    "workoutName": json["workoutName"],
                    "description": json.get("description"),
                    "dto": json,
                }
            return Resp({"workoutId": wid, "workoutName": json["workoutName"]})
        m = re.fullmatch(r"workout-service/schedule/(\d+)", path)
        assert m, path
        self._fault("schedule")
        wid = int(m.group(1))
        with self.g.lock:
            sid = self.g.next_id()
            w = self.g.library[wid]
            self.g.calendar.append(
                {
                    "workoutId": wid,
                    "scheduleDate": json["date"],
                    "workoutName": w["workoutName"],
                    "workoutType": sport_key(w),
                    "scheduledWorkoutId": sid,
                }
            )
        return Resp({"workoutScheduleId": sid, "workout": {"workoutId": wid}})

    def delete(self, domain, path, timeout=None, **kwargs):
        garmin_paths.check_garmin_request("DELETE", path, {})
        self.g.calls.append(("DELETE", path))
        m = re.fullmatch(r"workout-service/(schedule|workout)/(\d+)", path)
        assert m, path
        self._fault("delete")
        n = int(m.group(2))
        with self.g.lock:
            if m.group(1) == "schedule":
                before = len(self.g.calendar)
                self.g.calendar = [e for e in self.g.calendar if e.get("scheduledWorkoutId") != n]
                if len(self.g.calendar) == before:
                    raise ConnectionError("API Error 404 - Not Found")
            else:
                if n not in self.g.library:
                    raise ConnectionError("API Error 404 - Not Found")
                del self.g.library[n]
                # its calendar entries stay: Garmin is not known to remove them with the workout
        return Resp({})


class FakeGarmin:
    """upstream's Garmin client as plan_writes sees it: reads on the object, raw writes on .client."""

    def __init__(self):
        self.lock = threading.Lock()
        self.calls = []
        self.faults = {}
        self.read_faults = {}
        self.blocked = threading.Event()
        self.library = {}
        self.calendar = []
        self._id = 9000
        self.profile = PROFILE
        self.client = FakeRaw(self)

    def next_id(self):
        self._id += 1
        return self._id

    def _read(self, name):
        self.calls.append(("READ", name))
        fault = self.read_faults.get(name)
        if fault is not None:
            raise fault

    def get_stats(self, day):
        self._read("stats")
        return {"userProfileId": self.profile}

    def query_garmin_graphql(self, query):
        self._read("calendar")
        assert query["query"].startswith("query{workoutScheduleSummariesScalar")
        start, end = re.search(r'startDate:"([0-9-]+)", endDate:"([0-9-]+)"', query["query"]).groups()
        with self.lock:  # only the asked days, as Garmin answers
            return {
                "data": {
                    "workoutScheduleSummariesScalar": copy.deepcopy(
                        [e for e in self.calendar if start <= str(e.get("scheduleDate"))[:10] <= end]
                    )
                }
            }

    def get_workouts(self, start, limit):
        self._read("library")
        with self.lock:
            return [{k: v for k, v in w.items() if k != "dto"} for w in self.library.values()]

    def writes(self):
        return [c for c in self.calls if c[0] != "READ"]


class Clock:
    def __init__(self, start=T0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now += dt.timedelta(**kw)


def run(coro):
    return asyncio.run(coro)


class Base(unittest.TestCase):
    def setUp(self):
        garmin_paths.allow_plan_writes(set(garmin_paths.WRITE_PATHS))
        self.addCleanup(garmin_paths.allow_plan_writes, ())
        self.garmin = FakeGarmin()
        self.addCleanup(self._release)
        self.clock = Clock()
        self.store = ps.MemoryPlanStore(clock=self.clock)
        self.fp = self.store.account_fp(PROFILE)
        self.store.meta[ps.META_ACCOUNT] = self.fp
        self.confirm_answer = "unsupported"
        self.confirm_calls = []
        self.confirm_binds = []
        self.during_confirm = None  # an async hook run while the confirmation is open (the user's wait)
        self.may_write = True
        self.mono = [0.0]
        self.day = TODAY  # the service's today (the store's clock moves apart)
        self.svc = self.service()

    def _release(self):
        self.garmin.blocked.set()
        self.assertTrue(pw.join_write_threads(10))

    def service(self, get_client=None, **options):
        async def confirm(ctx, **summary):
            self.confirm_binds.append(summary.pop("bind", None))
            self.confirm_calls.append(summary)
            hook, self.during_confirm = self.during_confirm, None
            if hook is not None:
                await hook()
            if isinstance(self.confirm_answer, BaseException):
                raise self.confirm_answer
            return self.confirm_answer

        # join_s: how long run_request waits for a fake write's thread. A join ends as soon as the thread does, so
        # 10 s costs nothing unless a write blocks; 0.3 s (BLOCKED_JOIN_S) made a loaded machine see "unknown"
        # (review 1.4.2 R1 F2), so only the tests that block a write on purpose pass it.
        opts = {"sleep": lambda s: None, "join_s": 10.0, "clock": lambda: self.mono[0], **options}
        return pw.WriteService(
            get_client or (lambda: self.garmin),
            lambda: self.store,
            lambda: self.day,
            may_write=lambda: self.may_write,
            confirm=confirm,
            executor_options=opts,
        )

    def preview(self, sessions=None, plan_id=None, content="a", days=14, fixed=(), lt=None):
        answer = plan_answer(sessions if sessions is not None else default_sessions(), content)
        pid, version, changed = self.store.save_preview(
            self.fp, plan_id, dt.date(2027, 3, 5), 1, {"x": 1}, answer, answer["content_hash"]
        )
        snap = types.SimpleNamespace(fixed=fixed, lt_speed_mps=lt)
        commit = pw.commit_section(self.store, answer, snap, {"plan_id": pid, "version": version}, TODAY, days, PROFILE)
        return pid, commit

    def commit(self, pid, token):
        return json.loads(run(self.svc.commit(plan_id=pid, commit_token=token)))

    def cancel(self, pid, token=""):
        return json.loads(run(self.svc.cancel(plan_id=pid, cancel_token=token)))

    def rows(self, pid):
        return {r["workout_key"]: r for r in self.store.write_rows(pid)}

    def deletes(self):
        return [c[1] for c in self.garmin.writes() if c[0] == "DELETE"]


class Commit(Base):
    def test_commit_writes_every_session_once(self):
        pid, commit = self.preview()
        self.assertTrue(commit["token"].startswith("ct1."))
        self.assertEqual([o["op"] for o in commit["ops"]], ["create"] * 3)
        self.assertEqual(commit["dates"], ["2026-12-02", "2026-12-03", "2026-12-05"])
        out = self.commit(pid, commit["token"])
        self.assertEqual(out["status"], "done", out)
        self.assertEqual(out["confirmed_by"], "token")
        self.assertEqual([w["key"] for w in out["written"]], ["20261202-run", "20261203-run", "20261205-run"])
        self.assertEqual(len(self.garmin.library), 3)
        self.assertEqual(len(self.garmin.calendar), 3)
        self.assertEqual(len(self.garmin.writes()), 6)
        rows = self.rows(pid)
        self.assertEqual({r["state"] for r in rows.values()}, {"scheduled"})
        self.assertTrue(all(r["garmin_workout_id"] and r["garmin_schedule_id"] for r in rows.values()))
        self.assertEqual(self.store.get_plan(self.fp, pid)["status"], "active")
        tag = self.store.install_tag()
        for w in self.garmin.library.values():
            self.assertTrue(w["description"].startswith(f"coach-mcp {tag} {pid} 2026120"))
            self.assertTrue(w["workoutName"].startswith("Coach "))

    def test_same_token_twice_calls_garmin_no_more(self):
        pid, commit = self.preview()
        first = self.commit(pid, commit["token"])
        calls = len(self.garmin.calls)
        again = self.commit(pid, commit["token"])
        self.assertEqual(len(self.garmin.calls), calls)
        self.assertTrue(again.pop("replayed"))
        self.assertEqual(again, first)
        self.assertEqual(len(self.garmin.library), 3)

    def test_a_second_preview_with_nothing_new_has_no_token(self):
        pid, commit = self.preview()
        self.commit(pid, commit["token"])
        _pid, again = self.preview(plan_id=pid)
        self.assertIsNone(again["token"])
        self.assertEqual(again["ops"], [])

    def test_no_token_when_a_rule_check_fails_or_not_stored(self):
        answer = plan_answer(default_sessions())
        answer["invariants"] = {"ok": False}
        snap = types.SimpleNamespace(fixed=(), lt_speed_mps=None)
        self.assertIsNone(pw.commit_section(self.store, answer, snap, {"plan_id": None}, TODAY, 3, PROFILE)["token"])
        pid, _ = self.preview()
        out = pw.commit_section(self.store, answer, snap, {"plan_id": pid, "version": 1}, TODAY, 3, PROFILE)
        self.assertIsNone(out["token"])
        self.assertIn("invariants", out["why"])

    def test_commit_days_limit_the_window(self):
        pid, commit = self.preview(days=2)
        self.assertEqual([o["key"] for o in commit["ops"]], ["20261202-run"])
        for bad in (0, 22, "x", True):
            with self.assertRaises(pw.BadInput):
                pw.parse_commit_days(bad)
        self.assertEqual(pw.parse_commit_days(None), 7)

    def test_429_on_upload_is_partial_then_resumes(self):
        pid, commit = self.preview()
        self.garmin.faults["create"] = [None, GarminConnectTooManyRequestsError("Too many")]
        out = self.commit(pid, commit["token"])
        self.assertEqual(out["status"], "partial", out)
        self.assertEqual(out["retry_after_s"], 900)
        self.assertIn("15 minutes", out["note"])
        self.assertEqual(out["remaining"], 2)
        rows = self.rows(pid)
        self.assertEqual(rows["20261202-run"]["state"], "scheduled")
        self.assertEqual(rows["20261203-run"]["state"], "pending")
        self.assertEqual(self.store.tokens[ps.token_hash(commit["token"])]["status"], "partial")
        again = self.commit(pid, commit["token"])
        self.assertEqual(again["status"], "done", again)
        self.assertEqual(len(self.garmin.library), 3)
        self.assertEqual(len(self.garmin.calendar), 3)

    def test_429_on_schedule_keeps_the_workout_id(self):
        pid, commit = self.preview()
        self.garmin.faults["schedule"] = [ConnectionError("API Error 429 - Too Many Requests")]
        out = self.commit(pid, commit["token"])
        self.assertEqual((out["status"], out["retry_after_s"]), ("partial", 900))
        row = self.rows(pid)["20261202-run"]
        self.assertEqual(row["state"], "uploaded")
        wid = row["garmin_workout_id"]
        again = self.commit(pid, commit["token"])
        self.assertEqual(again["status"], "done")
        self.assertEqual(self.rows(pid)["20261202-run"]["garmin_workout_id"], wid)
        self.assertEqual(len(self.garmin.library), 3)
        self.assertEqual(len(self.garmin.calendar), 3)

    def test_connect_timeout_is_never_sent_and_read_timeout_is_unknown(self):
        pid, commit = self.preview()
        self.garmin.faults["create"] = [ConnectTimeout("connect")]
        out = self.commit(pid, commit["token"])
        self.assertEqual(out["status"], "partial", out)
        self.assertEqual(self.rows(pid)["20261202-run"]["state"], "pending")
        self.garmin.faults["create"] = [ReadTimeout("read")]
        out = self.commit(pid, commit["token"])
        self.assertEqual(out["status"], "unknown", out)
        self.assertEqual(out["retry_after_s"], pw.RETRY_AFTER_UNKNOWN_S)
        self.assertEqual(self.rows(pid)["20261202-run"]["state"], "unknown")
        self.assertEqual(len(self.garmin.library), 0)

    def test_a_late_post_after_the_timeout_leaves_one_workout(self):
        """The first upload hangs past the helper's wait and lands afterwards; the retry adopts it by its marker
        instead of uploading again: one workout and one calendar entry."""
        self.svc = self.service(join_s=BLOCKED_JOIN_S)  # a write blocks on purpose: do not wait 10 s for it
        pid, commit = self.preview(sessions=[session("20261202-run", TODAY + dt.timedelta(days=1))])
        self.garmin.faults["create"] = ["block"]
        out = self.commit(pid, commit["token"])
        self.assertEqual(out["status"], "unknown", out)
        self.assertEqual(self.rows(pid)["20261202-run"]["state"], "unknown")
        # Called again while the thread still runs: nothing is written, the row waits.
        again = self.commit(pid, commit["token"])
        self.assertEqual(again["status"], "partial", again)
        self.assertEqual(again["retry_after_s"], pw.RETRY_AFTER_UNKNOWN_S)
        self.garmin.blocked.set()
        self.assertTrue(pw.join_write_threads(10))
        self.assertEqual(len(self.garmin.library), 1)
        # The thread ended, but the quarantine has not passed yet.
        self.assertEqual(self.commit(pid, commit["token"])["status"], "partial")
        self.clock.advance(minutes=3)
        final = self.commit(pid, commit["token"])
        self.assertEqual(final["status"], "done", final)
        self.assertEqual(len(self.garmin.library), 1)
        self.assertEqual(len(self.garmin.calendar), 1)
        self.assertEqual(
            [c for c in self.garmin.writes() if c[1] == "workout-service/workout"],
            [("POST", "workout-service/workout")],
        )

    def test_an_unknown_upload_that_never_landed_is_sent_again(self):
        pid, commit = self.preview(sessions=[session("20261202-run", TODAY + dt.timedelta(days=1))])
        self.garmin.faults["create"] = [ReadTimeout("read")]
        self.assertEqual(self.commit(pid, commit["token"])["status"], "unknown")
        self.clock.advance(minutes=3)
        self.assertEqual(self.commit(pid, commit["token"])["status"], "done")
        self.assertEqual(len(self.garmin.library), 1)

    def test_an_unknown_schedule_is_settled_from_the_calendar(self):
        self.svc = self.service(join_s=BLOCKED_JOIN_S)  # a write blocks on purpose: do not wait 10 s for it
        pid, commit = self.preview(sessions=[session("20261202-run", TODAY + dt.timedelta(days=1))])
        self.garmin.faults["schedule"] = ["block"]
        self.assertEqual(self.commit(pid, commit["token"])["status"], "unknown")
        self.garmin.blocked.set()
        self.assertTrue(pw.join_write_threads(10))
        self.clock.advance(minutes=3)
        out = self.commit(pid, commit["token"])
        self.assertEqual(out["status"], "done", out)
        self.assertEqual(len(self.garmin.calendar), 1)
        self.assertEqual(self.rows(pid)["20261202-run"]["state"], "scheduled")

    def test_a_5xx_is_unknown_and_a_4xx_is_failed(self):
        pid, commit = self.preview()
        self.garmin.faults["create"] = [ConnectionError("API Error 400 - bad"), ConnectionError("API Error 502")]
        out = self.commit(pid, commit["token"])
        self.assertEqual(out["status"], "unknown", out)
        self.assertEqual(out["written"], [])
        rows = self.rows(pid)
        self.assertEqual((rows["20261202-run"]["state"], rows["20261203-run"]["state"]), ("failed", "unknown"))

    def test_calendar_read_fails_nothing_is_scheduled(self):
        pid, commit = self.preview()
        self.garmin.read_faults["calendar"] = ConnectionError("API Error 503")
        out = self.commit(pid, commit["token"])
        self.assertEqual((out["status"], out["reason"]), ("refused", "calendar_unreadable"))
        self.assertEqual(self.garmin.writes(), [])
        self.assertEqual(self.store.tokens[ps.token_hash(commit["token"])]["status"], "issued")
        del self.garmin.read_faults["calendar"]
        self.assertEqual(self.commit(pid, commit["token"])["status"], "done")

    def test_a_graphql_error_answer_is_unreadable_too(self):
        pid, commit = self.preview()
        self.garmin.query_garmin_graphql = lambda q: {"data": None, "errors": [{}]}
        self.assertEqual(self.commit(pid, commit["token"])["reason"], "calendar_unreadable")
        self.assertEqual(self.garmin.writes(), [])

    def test_a_rate_limited_read_says_when(self):
        pid, commit = self.preview()
        self.garmin.read_faults["stats"] = GarminConnectTooManyRequestsError("Too many")
        out = self.commit(pid, commit["token"])
        self.assertEqual((out["reason"], out["retry_after_s"]), ("garmin_unreadable", 900))

    def test_another_account_is_refused(self):
        pid, commit = self.preview()
        self.garmin.profile = 999
        self.assertEqual(self.commit(pid, commit["token"])["reason"], "other_account")
        self.assertEqual(self.garmin.writes(), [])

    def test_superseded_version_on_first_use_and_on_resume(self):
        pid, commit = self.preview()
        self.garmin.faults["create"] = [GarminConnectTooManyRequestsError("x")]
        self.assertEqual(self.commit(pid, commit["token"])["status"], "partial")
        self.preview(plan_id=pid, content="b")
        calls = len(self.garmin.calls)
        out = self.commit(pid, commit["token"])
        self.assertEqual((out["status"], out["reason"]), ("refused", "superseded"))
        self.assertEqual(len(self.garmin.calls), calls)

    def test_conflict_is_skipped(self):
        day = (TODAY + dt.timedelta(days=4)).isoformat()
        self.garmin.calendar.append(
            {"workoutId": 777, "scheduleDate": day, "workoutName": "TP easy run", "workoutType": "running", "id": 778}
        )
        pid, commit = self.preview()
        out = self.commit(pid, commit["token"])
        self.assertEqual(out["status"], "done", out)
        self.assertEqual(out["conflicts"], [{"key": "20261205-run", "date": day}])
        self.assertEqual(self.rows(pid)["20261205-run"]["state"], "conflict")
        self.assertEqual(len(self.garmin.library), 2)

    def test_calendar_changed_refuses(self):
        pid, commit = self.preview(lt=3.9)
        day = (TODAY + dt.timedelta(days=3)).isoformat()
        self.garmin.calendar.append(
            {
                "workoutId": 555,
                "scheduleDate": day,
                "workoutName": "Long ride",
                "workoutType": "cycling",
                "estimatedDurationInSecs": 4 * 3600,
                "id": 556,
            }
        )
        out = self.commit(pid, commit["token"])
        self.assertEqual(out["reason"], "calendar_changed")
        self.assertEqual(self.garmin.writes(), [])

    def test_a_long_session_seen_at_preview_is_no_change(self):
        day = TODAY + dt.timedelta(days=3)
        self.garmin.calendar.append(
            {
                "workoutId": 555,
                "scheduleDate": day.isoformat(),
                "workoutName": "Long ride",
                "workoutType": "cycling",
                "estimatedDurationInSecs": 4 * 3600,
                "id": 556,
            }
        )
        pid, commit = self.preview(fixed=(pe.FixedSession(date=day, sport="bike", long=True),), lt=3.9)
        self.assertEqual(self.commit(pid, commit["token"])["status"], "done")

    def test_budget_stops_at_eight_writes_then_continues(self):
        days = [TODAY + dt.timedelta(days=i) for i in range(1, 6)]
        pid, commit = self.preview(sessions=[session(pe.session_key(d), d) for d in days])
        out = self.commit(pid, commit["token"])
        self.assertEqual(out["status"], "partial", out)
        self.assertEqual(out["retry_after_s"], 0)
        self.assertIn("call this tool again", out["note"].lower())
        self.assertEqual(len(self.garmin.writes()), 8)
        again = self.commit(pid, commit["token"])
        self.assertEqual(again["status"], "done", again)
        self.assertEqual(len(self.garmin.writes()), 10)
        self.assertEqual(len(self.garmin.calendar), 5)

    def test_time_budget_stops_before_the_next_write(self):
        svc = self.service(clock=lambda: self.mono[0], write_start_s=15.0)
        pid, commit = self.preview()
        orig = self.garmin.client.post

        def slow(*a, **k):
            self.mono[0] += 10.0
            return orig(*a, **k)

        self.garmin.client.post = slow
        out = json.loads(run(svc.commit(plan_id=pid, commit_token=commit["token"])))
        self.assertEqual(out["status"], "partial")
        self.assertEqual(len(self.garmin.writes()), 2)

    def test_expired_and_unknown_tokens_are_refused_before_garmin(self):
        pid, commit = self.preview()
        self.clock.advance(minutes=31)
        self.assertEqual(self.commit(pid, commit["token"])["reason"], "expired")
        other = "ct1." + "A" * 32
        self.assertEqual(self.commit(pid, other)["reason"], "unknown_token")
        self.assertEqual(self.garmin.calls, [])

    def test_a_started_token_resumes_for_a_day(self):
        pid, commit = self.preview()
        self.garmin.faults["create"] = [GarminConnectTooManyRequestsError("x")]
        self.commit(pid, commit["token"])
        self.clock.advance(hours=23)
        self.assertEqual(self.commit(pid, commit["token"])["status"], "done")
        pid2, commit2 = self.preview(sessions=[session("20300323-run", TODAY + dt.timedelta(days=8))], content="c")
        self.garmin.faults["create"] = [GarminConnectTooManyRequestsError("x")]
        self.store.move_plan(pid, "cancelled")
        self.commit(pid2, commit2["token"])
        self.clock.advance(hours=25)
        self.assertEqual(self.commit(pid2, commit2["token"])["reason"], "expired")

    def test_no_write_permission_refuses_before_anything(self):
        self.may_write = False
        pid, commit = self.preview()
        out = self.commit(pid, commit["token"])
        self.assertEqual((out["status"], out["reason"]), ("refused", "no_write_permission"))
        self.assertEqual(self.cancel(pid)["reason"], "no_write_permission")
        self.assertEqual(self.garmin.calls, [])
        self.assertEqual(self.confirm_calls, [])
        self.assertEqual(self.store.tokens[ps.token_hash(commit["token"])]["status"], "issued")

    def test_bad_arguments(self):
        out = run(self.svc.commit(plan_id="x", commit_token="ct1." + "A" * 32))
        self.assertTrue(out.startswith("Error: Invalid input: plan_id"))
        pid, _ = self.preview()
        out = run(self.svc.commit(plan_id=pid, commit_token="xt1." + "A" * 32))
        self.assertTrue(out.startswith("Error: Invalid input: commit_token"))
        out = run(self.svc.cancel(plan_id=pid, cancel_token="nope"))
        self.assertTrue(out.startswith("Error: Invalid input: cancel_token"))

    def test_another_active_plan_is_refused(self):
        pid, commit = self.preview()
        self.commit(pid, commit["token"])
        pid2, commit2 = self.preview(sessions=[session("20300323-run", TODAY + dt.timedelta(days=8))], content="c")
        out = self.commit(pid2, commit2["token"])
        self.assertEqual(out["reason"], "another_plan_active")
        self.assertEqual(len(self.garmin.library), 3)

    def test_a_store_failure_answers_a_fixed_text(self):
        pid, commit = self.preview()

        class Broken:
            def token_row(self, *args):
                raise ps.StoreError("plans: database error")

        svc = pw.WriteService(
            lambda: self.garmin, lambda: Broken(), lambda: TODAY, may_write=lambda: True, confirm=None
        )
        with self.assertLogs("garmin_ext.plans", "WARNING"):
            self.assertEqual(run(svc.commit(plan_id=pid, commit_token=commit["token"])), pw.TEXT_DB)

    def test_a_store_failure_before_the_claim_is_refused_with_no_writes(self):
        """1.4.1 review C24: a StoreError before the token is claimed (move_plan, the version, the claim) reached
        the catch-all and answered `unknown`; nothing can have been written then, so it is refused."""
        pid, commit = self.preview()

        def broken(*a, **k):
            raise ps.StoreError("plans: database error TEST-ONLY")

        self.store.move_plan = broken
        with self.assertLogs("garmin_ext.plans", "WARNING") as logs:
            out = self.commit(pid, commit["token"])
        self.assertEqual((out["status"], out["reason"]), ("refused", "database"), out)
        self.assertEqual(self.garmin.writes(), [])
        self.assertNotIn("TEST-ONLY", "\n".join(logs.output))

    def test_a_store_failure_on_a_resumed_token_says_by_this_call(self):
        """Review 1.4.1 C7: a token left partial by a rate limit (one workout on Garmin) and a store failure before
        the claim on the next call answered "nothing was written to Garmin", untrue of the token. Each refusal
        text now speaks of this call only."""
        pid, commit = self.preview()
        self.garmin.faults["create"] = [None, GarminConnectTooManyRequestsError("Too many")]
        self.assertEqual(self.commit(pid, commit["token"])["status"], "partial")
        on_garmin = len(self.garmin.library)
        self.assertGreater(on_garmin, 0)
        real = self.store.install_tag

        def broken(*a, **k):
            raise ps.StoreError("plans: database error")

        self.store.install_tag = broken
        with self.assertLogs("garmin_ext.plans", "WARNING"):
            out = self.commit(pid, commit["token"])
        self.assertEqual((out["status"], out["reason"]), ("refused", "database"), out)
        self.assertIn("nothing was written to Garmin by this call", out["note"])
        self.assertEqual(len(self.garmin.library), on_garmin)
        self.store.install_tag = real
        self.assertEqual(self.commit(pid, commit["token"])["status"], "done")
        for text in (pw.TEXT_DB, pw.NOTE_REFUSED, pw.REFUSED_REASONS["plan_changed"]):
            self.assertIn("by this call", text)

    def test_an_unexpected_failure_is_unknown_never_raised(self):
        pid, commit = self.preview()
        self.garmin.client.post = lambda *a, **k: (_ for _ in ()).throw(KeyError("bug"))
        out = self.commit(pid, commit["token"])
        self.assertEqual(out["status"], "unknown", out)

        def boom(*a, **k):
            raise RuntimeError("TEST-ONLY")

        self.store.claim_token = boom
        pid2 = self.preview(sessions=[session("20300323-run", TODAY + dt.timedelta(days=8))], content="c")[0]
        del pid2
        with self.assertLogs("garmin_ext.plans", "ERROR") as logs:
            out = self.commit(pid, commit["token"])
        self.assertEqual(out["status"], "unknown")
        self.assertNotIn("TEST-ONLY", "\n".join(logs.output))

    def test_a_concurrent_call_for_the_same_plan_is_busy(self):
        pid, commit = self.preview()
        lock = self.svc._lock(pid)
        lock.acquire()
        try:
            self.assertEqual(self.commit(pid, commit["token"])["reason"], "busy")
        finally:
            lock.release()


class Replace(Base):
    def test_a_changed_day_is_replaced_new_first(self):
        pid, commit = self.preview()
        self.commit(pid, commit["token"])
        old = self.rows(pid)["20261205-run"]
        changed = default_sessions()
        changed[2] = session("20261205-run", TODAY + dt.timedelta(days=5), km=9.0)
        _pid, commit2 = self.preview(sessions=changed, plan_id=pid, content="b")
        self.assertEqual(
            [(o["op"], o["key"]) for o in commit2["ops"]],
            [("create", "20261205-run"), ("delete", f"20261205-run~{old['dto_hash'][:8]}")],
        )
        mark = len(self.garmin.calls)
        out = self.commit(pid, commit2["token"])
        self.assertEqual(out["status"], "done", out)
        self.assertEqual(out["replaced"], [{"key": "20261205-run", "date": old["date_local"].isoformat()}])
        writes = [c for c in self.garmin.calls[mark:] if c[0] != "READ"]
        self.assertEqual([c[0] for c in writes], ["POST", "POST", "DELETE", "DELETE"])
        self.assertNotIn(old["garmin_workout_id"], self.garmin.library)
        self.assertEqual(len(self.garmin.calendar), 3)
        rows = self.rows(pid)
        self.assertEqual(rows[f"20261205-run~{old['dto_hash'][:8]}"]["state"], "deleted")
        self.assertEqual(rows["20261205-run"]["state"], "scheduled")

    def test_a_day_that_left_the_plan_is_deleted_and_a_linked_one_kept(self):
        pid, commit = self.preview()
        self.commit(pid, commit["token"])
        self.store.workout_rows[(pid, "20261202-run")]["linked_activity_id"] = 42
        _pid, commit2 = self.preview(sessions=default_sessions()[1:2], plan_id=pid, content="b")
        self.assertEqual([(o["op"], o["key"]) for o in commit2["ops"]], [("delete", "20261205-run")])
        self.assertEqual(self.commit(pid, commit2["token"])["status"], "done")
        self.assertEqual(len(self.garmin.calendar), 2)


class Cancel(Base):
    def other_workouts(self):
        with self.garmin.lock:
            for wid, name, desc, days, sport in (
                (501, "Coach Easy", "coach-mcp ffffffff " + "0" * 32 + " 20261202-run h00000000", 6, "running"),
                (502, "TP Ride", "from TrainingPeaks", 4, "cycling"),
            ):
                self.garmin.library[wid] = {"workoutId": wid, "workoutName": name, "description": desc}
                self.garmin.calendar.append(
                    {
                        "workoutId": wid,
                        "workoutName": name,
                        "workoutType": sport,
                        "scheduleDate": (TODAY + dt.timedelta(days=days)).isoformat(),
                        "id": wid + 1000,
                    }
                )

    def test_cancel_previews_then_deletes_only_ours(self):
        self.other_workouts()
        pid, commit = self.preview()
        self.assertEqual(self.commit(pid, commit["token"])["status"], "done")
        writes_before = len(self.garmin.writes())
        prev = self.cancel(pid)
        self.assertEqual(prev["status"], "preview")
        self.assertEqual(len(self.garmin.writes()), writes_before)
        self.assertTrue(prev["cancel"]["token"].startswith("xt1."))
        self.assertEqual(len(prev["cancel"]["ops"]), 3)
        out = self.cancel(pid, prev["cancel"]["token"])
        self.assertEqual(out["status"], "done", out)
        self.assertEqual(len(out["deleted"]), 3)
        self.assertEqual(set(self.garmin.library), {501, 502})
        self.assertEqual({e["workoutId"] for e in self.garmin.calendar}, {501, 502})
        self.assertEqual(self.store.get_plan(self.fp, pid)["status"], "cancelled")
        deleted = {c[1] for c in self.garmin.writes() if c[0] == "DELETE"}
        self.assertFalse({p for p in deleted if p.endswith(("/501", "/502", "/1501", "/1502"))})

    def test_cancel_keeps_linked_and_past_workouts(self):
        pid, commit = self.preview()
        self.commit(pid, commit["token"])
        self.store.workout_rows[(pid, "20261202-run")]["linked_activity_id"] = 42
        self.store.workout_rows[(pid, "20261203-run")]["date_local"] = TODAY - dt.timedelta(days=1)
        prev = self.cancel(pid)
        self.assertEqual({k["reason"] for k in prev["kept"]}, {"linked to an activity", "in the past"})
        self.assertEqual([o["key"] for o in prev["cancel"]["ops"]], ["20261205-run"])
        self.assertEqual(self.cancel(pid, prev["cancel"]["token"])["status"], "done")
        self.assertEqual(len(self.garmin.library), 2)

    def test_a_gone_workout_counts_as_deleted(self):
        pid, commit = self.preview()
        self.commit(pid, commit["token"])
        with self.garmin.lock:
            self.garmin.library.clear()
            self.garmin.calendar.clear()
        prev = self.cancel(pid)
        out = self.cancel(pid, prev["cancel"]["token"])
        self.assertEqual(out["status"], "done", out)
        self.assertEqual({r["state"] for r in self.rows(pid).values()}, {"deleted"})

    def test_a_429_on_delete_is_partial(self):
        pid, commit = self.preview()
        self.commit(pid, commit["token"])
        prev = self.cancel(pid)
        self.garmin.faults["delete"] = [GarminConnectTooManyRequestsError("x")]
        out = self.cancel(pid, prev["cancel"]["token"])
        self.assertEqual((out["status"], out["retry_after_s"]), ("partial", 900))
        self.assertEqual(self.store.get_plan(self.fp, pid)["status"], "active")
        self.assertEqual(self.cancel(pid, prev["cancel"]["token"])["status"], "done")
        self.assertEqual(self.garmin.library, {})

    def test_cancel_of_an_unknown_plan(self):
        self.assertEqual(self.cancel("0" * 32)["reason"], "unknown_plan")


class Confirmation(Base):
    def test_accepted_is_confirmed_by_elicitation(self):
        self.confirm_answer = "accepted"
        pid, commit = self.preview()
        out = self.commit(pid, commit["token"])
        self.assertEqual((out["status"], out["confirmed_by"]), ("done", "elicitation"))
        self.assertEqual(
            self.confirm_calls,
            [
                {
                    "action": "commit",
                    "count": 3,
                    "dates": ["2026-12-02", "2026-12-03", "2026-12-05"],
                    "roles": ["easy", "easy", "threshold"],
                }
            ],
        )

    def test_a_replacement_asks_for_the_adds_and_the_removes_apart(self):
        pid, commit = self.preview()
        self.commit(pid, commit["token"])
        changed = default_sessions()[:2]
        changed[1] = session("20261203-run", TODAY + dt.timedelta(days=2), role="threshold", km=12.0, hard=True)
        _p, commit2 = self.preview(sessions=changed, plan_id=pid, content="b")
        self.confirm_answer = "declined"
        self.assertEqual(self.commit(pid, commit2["token"])["status"], "declined")
        self.assertEqual(
            self.confirm_calls[-1],
            {
                "action": "commit",
                "count": 1,
                "dates": ["2026-12-03"],
                "roles": ["threshold"],
                "removes": 2,
                "remove_dates": ["2026-12-03", "2026-12-05"],
                "remove_roles": ["easy", "threshold"],
            },
        )

    def test_declined_cancelled_timeout_write_nothing_and_the_token_stays(self):
        pid, commit = self.preview()
        for answer in ("declined", TimeoutError(), asyncio.CancelledError(), "something else"):
            with self.subTest(answer=repr(answer)):
                self.confirm_answer = answer if not isinstance(answer, asyncio.CancelledError) else "declined"
                out = self.commit(pid, commit["token"])
                self.assertEqual(out["status"], "declined", out)
                self.assertIn("Do not call this tool again", out["note"])
        self.assertEqual(self.garmin.calls, [])
        self.assertEqual(self.store.tokens[ps.token_hash(commit["token"])]["status"], "issued")
        self.confirm_answer = "accepted"
        self.assertEqual(self.commit(pid, commit["token"])["status"], "done")

    def test_without_elicitation_the_token_path(self):
        self.confirm_answer = "unsupported"
        pid, commit = self.preview()
        self.assertEqual(self.commit(pid, commit["token"])["confirmed_by"], "token")

    def test_a_resumed_token_is_not_asked_again(self):
        self.confirm_answer = "accepted"
        pid, commit = self.preview()
        self.garmin.faults["create"] = [GarminConnectTooManyRequestsError("x")]
        self.commit(pid, commit["token"])
        self.confirm_answer = "declined"
        out = self.commit(pid, commit["token"])
        self.assertEqual((out["status"], out["confirmed_by"]), ("done", "elicitation"))
        self.assertEqual(len(self.confirm_calls), 1)

    def test_cancel_asks_too(self):
        pid, commit = self.preview()
        self.commit(pid, commit["token"])
        prev = self.cancel(pid)
        self.confirm_answer = "declined"
        self.assertEqual(self.cancel(pid, prev["cancel"]["token"])["status"], "declined")
        self.assertEqual(len(self.garmin.library), 3)
        self.assertEqual(self.confirm_calls[-1]["action"], "cancel")

    def test_default_hooks_refuse_without_plan_confirm(self):
        import sys
        from unittest import mock

        with mock.patch.dict(sys.modules, {"plan_confirm": None}):
            self.assertFalse(pw.default_may_write())
            self.assertEqual(run(pw.default_confirm(None, action="commit")), "declined")
        module = types.ModuleType("plan_confirm")
        module.caller_may_write = lambda: True

        async def confirm(ctx, **summary):
            return "accepted"

        module.confirm = confirm
        with mock.patch.dict(sys.modules, {"plan_confirm": module}):
            self.assertTrue(pw.default_may_write())
            self.assertEqual(run(pw.default_confirm(None, action="commit")), "accepted")
            module.caller_may_write = lambda: 1 / 0
            self.assertFalse(pw.default_may_write())


class Lifecycle(Base):
    """Rows that left Garmin, unsettled replacements, a cancelled tool call, stale cancel tokens."""

    def test_a_session_readded_after_its_delete_is_written_again(self):
        pid, c1 = self.preview()
        self.assertEqual(self.commit(pid, c1["token"])["status"], "done")
        _p, c2 = self.preview(sessions=default_sessions()[:2], plan_id=pid, content="b")
        self.assertEqual(self.commit(pid, c2["token"])["status"], "done")
        self.assertEqual(self.rows(pid)["20261205-run"]["state"], "deleted")
        _p, c3 = self.preview(plan_id=pid, content="c")
        self.assertEqual([(o["op"], o["key"]) for o in c3["ops"]], [("create", "20261205-run")])
        out = self.commit(pid, c3["token"])
        self.assertEqual((out["status"], [w["key"] for w in out["written"]]), ("done", ["20261205-run"]))
        self.assertEqual(self.rows(pid)["20261205-run"]["state"], "scheduled")
        self.assertEqual((len(self.garmin.library), len(self.garmin.calendar)), (3, 3))
        self.assertIsNone(self.preview(plan_id=pid, content="d")[1]["token"])

    def test_a_session_readded_while_its_delete_is_unfinished(self):
        pid, c1 = self.preview()
        self.commit(pid, c1["token"])
        _p, c2 = self.preview(sessions=default_sessions()[:2], plan_id=pid, content="b")
        self.garmin.faults["delete"] = [None, ConnectionError("API Error 503 - Service Unavailable")]
        self.assertEqual(self.commit(pid, c2["token"])["status"], "partial")
        self.assertEqual(self.rows(pid)["20261205-run"]["state"], "deleting")
        _p, c3 = self.preview(plan_id=pid, content="c")
        out = self.commit(pid, c3["token"])
        self.assertEqual(out["status"], "done", out)
        self.assertEqual(self.rows(pid)["20261205-run"]["state"], "scheduled")
        self.assertEqual((len(self.garmin.library), len(self.garmin.calendar)), (3, 3))

    def test_a_replacement_of_an_unknown_workout_deletes_the_old_one_with_the_next_token(self):
        """When the token was issued the old workout was `unknown`, so its ops name no delete: the token writes
        only its ops (the replacement) and keeps the old workout (kept[]); the next preview lists its delete
        (and the confirmation its remove), and that token deletes it."""
        self.svc = self.service(join_s=BLOCKED_JOIN_S)  # a write blocks on purpose: do not wait 10 s for it
        day = TODAY + dt.timedelta(days=1)
        pid, c1 = self.preview(sessions=[session("20261202-run", day)])
        self.garmin.faults["schedule"] = ["block"]
        self.assertEqual(self.commit(pid, c1["token"])["status"], "unknown")
        self.garmin.blocked.set()
        self.assertTrue(pw.join_write_threads(10))
        old = self.rows(pid)["20261202-run"]["garmin_workout_id"]
        _p, c2 = self.preview(sessions=[session("20261202-run", day, km=10.0)], plan_id=pid, content="b")
        self.assertEqual([(o["op"], o["key"]) for o in c2["ops"]], [("create", "20261202-run")])
        self.clock.advance(minutes=3)
        self.confirm_answer = "accepted"
        out = self.commit(pid, c2["token"])
        self.assertEqual(out["status"], "done", out)
        self.assertEqual(
            self.confirm_calls[-1], {"action": "commit", "count": 1, "dates": [day.isoformat()], "roles": ["easy"]}
        )
        self.assertIn(old, self.garmin.library, "a workout outside the token's ops was deleted")
        self.assertEqual(self.deletes(), [])
        self.assertEqual(
            out["kept"],
            [{"key": "20261202-run", "date": day.isoformat(), "role": "easy", "reason": pw.REASON_RETIRED_KEPT}],
        )
        self.assertEqual(out["replaced"], [])
        _p, c3 = self.preview(sessions=[session("20261202-run", day, km=10.0)], plan_id=pid, content="b")
        retired = [k for k in self.rows(pid) if "~" in k]
        self.assertEqual([(o["op"], o["key"]) for o in c3["ops"]], [("delete", retired[0])])
        out = self.commit(pid, c3["token"])
        self.assertEqual(
            self.confirm_calls[-1],
            {
                "action": "commit",
                "count": 0,
                "dates": [],
                "roles": [],
                "removes": 1,
                "remove_dates": [day.isoformat()],
                "remove_roles": ["easy"],
            },
        )
        self.assertEqual(out["status"], "done", out)
        self.assertNotIn(old, self.garmin.library)
        self.assertEqual(len(self.garmin.library), 1)
        self.assertEqual([e["workoutId"] for e in self.garmin.calendar], list(self.garmin.library))
        self.assertEqual(out["replaced"], [{"key": "20261202-run", "date": day.isoformat()}])

    def test_a_retired_row_left_on_garmin_is_deleted_by_the_next_commit(self):
        pid, c1 = self.preview()
        self.commit(pid, c1["token"])
        row = dict(self.rows(pid)["20261205-run"])
        retired = "20261205-run~" + row["dto_hash"][:8]
        self.store.put_workout(pid, {**row, "workout_key": retired})
        self.store.put_workout(pid, {**row, "state": "pending", "garmin_workout_id": None, "garmin_schedule_id": None})
        _p, c2 = self.preview(plan_id=pid, content="b")
        self.assertIn(("delete", retired), [(o["op"], o["key"]) for o in c2["ops"]])
        self.assertEqual(self.commit(pid, c2["token"])["status"], "done")
        self.assertEqual(self.rows(pid)[retired]["state"], "deleted")
        self.assertNotIn(row["garmin_workout_id"], self.garmin.library)

    def test_a_cancelled_call_keeps_the_lock_until_its_writes_end(self):
        pid, c1 = self.preview()
        svc = self.service(join_s=30)
        self.garmin.faults["create"] = [None, "block"]

        async def main():
            task = asyncio.create_task(svc.commit(plan_id=pid, commit_token=c1["token"]))
            for _ in range(250):
                await asyncio.sleep(0.02)
                if len([c for c in self.garmin.calls if c[1] == "workout-service/workout"]) >= 2:
                    break
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            second = json.loads(await svc.commit(plan_id=pid, commit_token=c1["token"]))
            self.garmin.blocked.set()
            return second

        second = run(main())
        self.assertEqual((second["status"], second["reason"]), ("refused", "busy"))
        self.assertTrue(pw.join_write_threads(10))
        self.assertEqual(len(self.garmin.library), 3, "no session written twice")

    def test_a_cancel_token_does_not_cover_workouts_committed_after_it(self):
        pid, c1 = self.preview()
        prev = self.cancel(pid)
        self.assertEqual(prev["cancel"]["ops"], [])
        self.assertEqual(self.commit(pid, c1["token"])["status"], "done")
        out = self.cancel(pid, prev["cancel"]["token"])
        # Issued while the plan was a draft; the commit started it (plan_changed is checked first, before the
        # reads that would also find the token superseded).
        self.assertEqual((out["status"], out["reason"]), ("refused", "plan_changed"))
        self.assertEqual(self.store.get_plan(self.fp, pid)["status"], "active")
        # The plan already active: a commit after the cancel preview adds a workout the token did not list.
        prev = self.cancel(pid)
        _p, c2 = self.preview(
            sessions=default_sessions() + [session("20261206-run", TODAY + dt.timedelta(days=5))],
            plan_id=pid,
            content="b",
        )
        self.assertEqual(self.commit(pid, c2["token"])["status"], "done")
        out = self.cancel(pid, prev["cancel"]["token"])
        self.assertEqual((out["status"], out["reason"]), ("refused", "superseded"))
        self.assertEqual(len(self.garmin.calendar), 4)

    def test_a_refused_delete_leaves_the_cancel_partial_and_the_plan_open(self):
        pid, c1 = self.preview()
        self.commit(pid, c1["token"])
        prev = self.cancel(pid)
        self.garmin.faults["delete"] = [ConnectionError("API Error 400 - Bad Request")]
        out = self.cancel(pid, prev["cancel"]["token"])
        self.assertEqual(out["status"], "partial", out)
        self.assertEqual(len(out["failed"]), 1)
        self.assertIn("Garmin Connect", out["note"])
        self.assertEqual(self.store.get_plan(self.fp, pid)["status"], "active")

    def test_the_plan_is_looked_up_for_the_history_account_only(self):
        pid, c1 = self.preview()
        self.store.meta[ps.META_ACCOUNT] = self.store.account_fp("999")
        self.assertEqual(self.commit(pid, c1["token"])["reason"], "unknown_plan")
        self.assertEqual(self.cancel(pid)["reason"], "unknown_plan")
        self.store.meta[ps.META_ACCOUNT] = self.fp
        self.garmin.profile = "999"
        self.assertEqual(self.commit(pid, c1["token"])["reason"], "other_account")
        self.assertEqual(self.garmin.writes(), [])


class Guards(Base):
    """The security review's findings on the write path (each test failed before its fix)."""

    def _own(self, n, *, description=True):
        with self.garmin.lock:
            for i in range(n):
                w = {"workoutId": 100 + i, "workoutName": f"Mine {i}"}
                if description:
                    w["description"] = "the user's own"
                self.garmin.library[100 + i] = w

    def _paged(self, *, honour_start=True):
        orig = self.garmin.get_workouts

        def paged(start, limit):  # oldest first: a landed upload sits on the last page
            items = sorted(orig(start, limit), key=lambda w: w["workoutId"])
            return items[start : start + limit] if honour_start else items[:limit]

        self.garmin.get_workouts = paged

    def _landed_late(self, pid, token):
        self.svc = self.service(join_s=BLOCKED_JOIN_S)  # a write blocks on purpose: do not wait 10 s for it
        self.garmin.faults["create"] = ["block"]  # the POST outlives the call (read timeout) and lands later
        self.assertEqual(self.commit(pid, token)["status"], "unknown")
        self.garmin.blocked.set()
        self.assertTrue(pw.join_write_threads(5))
        self.garmin.blocked.clear()
        self.clock.advance(minutes=5)  # quarantine over

    def _copies(self, pid, key):
        head = f"coach-mcp {self.store.install_tag()} {pid} {key} "
        return [w for w in self.garmin.library.values() if str(w.get("description", "")).startswith(head)]

    def test_a_landed_upload_on_a_later_library_page_is_adopted(self):
        self._own(100)
        self._paged()
        pid, c = self.preview(sessions=[session("20261202-run", TODAY + dt.timedelta(days=1))])
        self._landed_late(pid, c["token"])
        again = self.commit(pid, c["token"])
        self.assertEqual(again["status"], "done", again)
        self.assertEqual(len(self._copies(pid, "20261202-run")), 1, "one token wrote the same workout twice")
        self.assertEqual(self.garmin.writes().count(("POST", "workout-service/workout")), 1)
        self.assertEqual(self.garmin.calls.count(("READ", "library")), 2)  # two pages read

    def test_an_incomplete_listing_keeps_the_upload_unknown(self):
        for honour_start, own in ((False, 150), (True, pw.LIBRARY_LIMIT * pw.LIBRARY_MAX_PAGES + 5)):
            with self.subTest(honour_start=honour_start):
                self.setUp()
                self._own(own)
                self._paged(honour_start=honour_start)
                pid, c = self.preview(sessions=[session("20261202-run", TODAY + dt.timedelta(days=1))])
                self.garmin.faults["create"] = [ReadTimeout("read")]  # never landed, but that cannot be told
                self.assertEqual(self.commit(pid, c["token"])["status"], "unknown")
                self.clock.advance(minutes=5)
                again = self.commit(pid, c["token"])
                self.assertEqual((again["status"], again["retry_after_s"]), ("partial", pw.RETRY_AFTER_UNKNOWN_S))
                self.assertEqual(self.rows(pid)["20261202-run"]["state"], "unknown")
                self.assertEqual(self.garmin.writes().count(("POST", "workout-service/workout")), 1)
                self._release()

    def test_a_listing_without_descriptions_never_uploads_again(self):
        pid, c = self.preview(sessions=[session("20261202-run", TODAY + dt.timedelta(days=1))])
        self._landed_late(pid, c["token"])
        orig = self.garmin.get_workouts
        self.garmin.get_workouts = lambda start, limit: [
            {k: v for k, v in w.items() if k != "description"} for w in orig(start, limit)
        ]
        again = self.commit(pid, c["token"])
        self.assertEqual(again["status"], "partial", again)
        self.assertEqual(self.rows(pid)["20261202-run"]["state"], "unknown")
        self.assertEqual(len(self._copies(pid, "20261202-run")), 1)
        self.garmin.get_workouts = orig  # the description is back: the landed upload is adopted
        self.assertEqual(self.commit(pid, c["token"])["status"], "done")
        self.assertEqual(len(self._copies(pid, "20261202-run")), 1)
        self.assertEqual(self.garmin.writes().count(("POST", "workout-service/workout")), 1)
        # Workouts not named as this server names them leave no doubt: an upload that never landed goes again.
        self._own(3, description=False)
        _p, c2 = self.preview(
            sessions=[
                session("20261202-run", TODAY + dt.timedelta(days=1)),
                session("20261204-run", TODAY + dt.timedelta(days=3)),
            ],
            plan_id=pid,
            content="e",
        )
        self.assertEqual([(o["op"], o["key"]) for o in c2["ops"]], [("create", "20261204-run")])
        self.garmin.faults["create"] = [ReadTimeout("read")]
        self.assertEqual(self.commit(pid, c2["token"])["status"], "unknown")
        self.clock.advance(minutes=5)
        self.assertEqual(self.commit(pid, c2["token"])["status"], "done")
        self.assertEqual(self.garmin.writes().count(("POST", "workout-service/workout")), 3)

    def test_an_unknown_upload_never_adopts_a_workout_another_row_owns(self):
        """A day replaced back to an earlier content while that content's old workout is still on Garmin (retired
        row K~h): two library workouts carry the same marker; the unknown upload adopts the one no row owns."""
        self.svc = self.service(join_s=BLOCKED_JOIN_S)  # a write blocks on purpose: do not wait 10 s for it
        d1 = TODAY + dt.timedelta(days=1)
        key = "20261202-run"
        pid, c1 = self.preview(sessions=[session(key, d1, km=8.0)], content="a")
        self.assertEqual(self.commit(pid, c1["token"])["status"], "done")
        first = self.rows(pid)[key]["garmin_workout_id"]
        _, c2 = self.preview(sessions=[session(key, d1, km=10.0)], plan_id=pid, content="b")
        self.garmin.faults["delete"] = [ConnectionError("API Error 400 - Bad Request")]
        self.commit(pid, c2["token"])
        self.assertIn(first, self.garmin.library)  # the retired row's workout stays
        _, c3 = self.preview(sessions=[session(key, d1, km=8.0)], plan_id=pid, content="c")
        self._landed_late(pid, c3["token"])
        self.assertEqual(len(self._copies(pid, key)), 3)
        out = self.commit(pid, c3["token"])
        self.assertEqual(out["status"], "done", out)
        row = self.rows(pid)[key]
        self.assertNotEqual(row["garmin_workout_id"], first)
        self.assertIn(
            row["garmin_workout_id"], self.garmin.library, "the plan's row points at a workout this same call deleted"
        )
        self.assertNotIn(first, self.garmin.library)
        self.assertEqual([e["workoutId"] for e in self.garmin.calendar], [row["garmin_workout_id"]])
        self.assertEqual(self.garmin.writes().count(("POST", "workout-service/workout")), 3)

    def test_a_token_resumed_after_midnight_keeps_todays_workout(self):
        d1, d2, d3 = (TODAY + dt.timedelta(days=n) for n in (1, 2, 3))
        v1 = [session("20261202-run", d1), session("20261203-run", d2)]
        pid, c1 = self.preview(sessions=v1, content="a")
        self.assertEqual(self.commit(pid, c1["token"])["status"], "done")
        wid_d1 = self.rows(pid)["20261202-run"]["garmin_workout_id"]
        v2 = [session("20261203-run", d2), session("20261204-run", d3)]  # D+1 leaves, D+3 comes
        _, c2 = self.preview(sessions=v2, plan_id=pid, content="b")
        self.assertEqual([o["op"] for o in c2["ops"]], ["create", "delete"])
        self.garmin.faults["create"] = [GarminConnectTooManyRequestsError("Too many")]
        self.assertEqual(self.commit(pid, c2["token"])["status"], "partial")
        self.clock.advance(hours=20)  # next day, inside the token's 24 h: D+1 is today now
        self.day = d1
        again = self.commit(pid, c2["token"])
        self.assertEqual(again["status"], "done", again)
        self.assertIn(wid_d1, self.garmin.library, "today's workout was deleted by a token resumed past midnight")
        self.assertEqual(self.deletes(), [])
        self.assertEqual(
            again["kept"], [{"key": "20261202-run", "date": d1.isoformat(), "role": "easy", "reason": "today"}]
        )
        self.assertEqual([w["key"] for w in again["written"]], ["20261204-run"])

    def test_a_create_of_a_day_that_became_today_is_skipped(self):
        d1 = TODAY + dt.timedelta(days=1)
        pid, c = self.preview(sessions=[session("20261202-run", d1)])
        self.confirm_answer = "accepted"
        self.day = d1  # the token is first used on the next day (inside its first 30 min)
        out = self.commit(pid, c["token"])
        self.assertEqual(out["status"], "done", out)
        self.assertEqual(self.confirm_calls[-1], {"action": "commit", "count": 0, "dates": [], "roles": []})
        self.assertEqual(self.garmin.writes(), [])
        self.assertEqual(
            out["kept"], [{"key": "20261202-run", "date": d1.isoformat(), "role": "easy", "reason": "today"}]
        )
        # A patched session of today in a token issued today (rule A8) still replaces today's workout.
        ops = pw.commit_ops(
            plan_answer([session("20261202-run", d1)]),
            [],
            today=d1,
            days=7,
            tag="t",
            plan_id=pid,
            fixed_hard=[],
            lt_speed=None,
        )
        self.assertIsNone(pw.skip_reason([d1], d1, pw.issued_on(ops), "commit"))
        self.assertEqual(pw.skip_reason([d1], d1, pw.issued_on(ops), "cancel"), "today")
        self.assertEqual(pw.skip_reason([d1], d1, pw.issued_on({}), "commit"), "today")
        self.assertEqual(pw.skip_reason([TODAY], d1, d1, "commit"), "in the past")

    def test_cancel_keeps_todays_workout(self):
        pid, c = self.preview()
        self.assertEqual(self.commit(pid, c["token"])["status"], "done")
        wid = self.rows(pid)["20261202-run"]["garmin_workout_id"]
        self.day = TODAY + dt.timedelta(days=1)  # that workout is today's now (not linked)
        prev = self.cancel(pid)
        self.assertEqual([o["key"] for o in prev["cancel"]["ops"]], ["20261203-run", "20261205-run"])
        self.assertEqual(
            prev["kept"], [{"key": "20261202-run", "date": "2026-12-02", "role": "easy", "reason": "today"}]
        )
        out = self.cancel(pid, prev["cancel"]["token"])
        self.assertEqual(out["status"], "done", out)
        self.assertIn(wid, self.garmin.library, "plan_cancel deleted today's workout")
        self.assertEqual(len(out["deleted"]), 2)
        self.assertEqual(self.store.get_plan(self.fp, pid)["status"], "cancelled")

    def test_midnight_during_the_confirmation_keeps_the_new_today(self):
        """The day is read again under the lock, after the user's answer: a cancel accepted just after local
        midnight keeps the workout that became today's (scan F1-02)."""
        pid, c = self.preview()
        self.assertEqual(self.commit(pid, c["token"])["status"], "done")
        wid = self.rows(pid)["20261202-run"]["garmin_workout_id"]
        prev = self.cancel(pid)
        self.assertEqual(len(prev["cancel"]["ops"]), 3)

        async def midnight():
            self.day = TODAY + dt.timedelta(days=1)

        self.confirm_answer, self.during_confirm = "accepted", midnight
        out = self.cancel(pid, prev["cancel"]["token"])
        self.assertEqual(out["status"], "done", out)
        self.assertIn(wid, self.garmin.library, "plan_cancel deleted the workout that became today's")
        self.assertEqual(
            out["kept"], [{"key": "20261202-run", "date": "2026-12-02", "role": "easy", "reason": "today"}]
        )
        self.assertEqual(len(out["deleted"]), 2)

    def test_a_token_finished_while_its_confirmation_was_open_is_replayed(self):
        """One token sent twice: the first call finishes while the second's confirmation is open. The second reads
        the token again under the lock and replays the stored answer: no Garmin call, the stored result kept
        (scan F1-03). An active plan: the first call leaves its status and version as they were."""
        pid, _c = self.preview()
        self.store.move_plan(pid, "active", today=TODAY)
        _p, c = self.preview(plan_id=pid)  # same content, same version: issued while active
        first, calls = {}, []

        async def other_call():
            first.update(json.loads(await self.svc.commit(plan_id=pid, commit_token=c["token"])))
            calls.append(len(self.garmin.calls))

        self.confirm_answer, self.during_confirm = "accepted", other_call
        second = self.commit(pid, c["token"])
        self.assertEqual((first["status"], len(first["written"])), ("done", 3), first)
        self.assertEqual(len(self.garmin.calls), calls[0], "the second call read Garmin again")
        self.assertTrue(second.pop("replayed", False), second)
        self.assertEqual(second, first)
        stored = self.store.tokens[ps.token_hash(c["token"])]
        self.assertEqual((stored["status"], stored["result"]), ("done", first))

    def test_a_token_finished_elsewhere_before_the_claim_is_replayed(self):
        """The claim is conditional on both stores: a token finished after the check under the lock (by a call the
        process's lock does not cover) is not run again; its stored answer is replayed."""
        pid, c = self.preview()
        elsewhere = {"status": "done", "plan_id": pid, "confirmed_by": "token", "written": [], "remaining": 0}
        claim = self.store.claim_token

        def finished_first(token):
            self.store.finish_token(token, "done", elsewhere)
            return claim(token)

        self.store.claim_token = finished_first
        out = self.commit(pid, c["token"])
        self.assertTrue(out.pop("replayed", False), out)
        self.assertEqual(out, elsewhere)
        self.assertEqual(self.garmin.writes(), [])
        self.assertEqual(self.store.tokens[ps.token_hash(c["token"])]["result"], elsewhere)

    def test_a_first_use_after_the_window_closed_during_the_confirmation_is_refused(self):
        """First use within 30 minutes of issue (SECURITY.md) counts when the write starts, not when the call
        arrived (scan F1-03)."""
        pid, c = self.preview()

        async def late():
            self.clock.advance(minutes=31)

        self.confirm_answer, self.during_confirm = "accepted", late
        out = self.commit(pid, c["token"])
        self.assertEqual((out["status"], out.get("reason")), ("refused", "expired"), out)
        self.assertEqual(self.garmin.calls, [])
        self.assertEqual(self.store.tokens[ps.token_hash(c["token"])]["status"], "issued")

    def test_a_cancel_token_run_on_the_next_day_keeps_the_new_today(self):
        pid, c = self.preview()
        self.commit(pid, c["token"])
        prev = self.cancel(pid)
        self.assertEqual(len(prev["cancel"]["ops"]), 3)
        self.day = TODAY + dt.timedelta(days=1)
        out = self.cancel(pid, prev["cancel"]["token"])
        self.assertEqual(out["status"], "done", out)
        self.assertEqual([k["reason"] for k in out["kept"]], ["today"])
        self.assertEqual(len(self.garmin.library), 1)

    def test_a_token_is_refused_when_the_plan_status_changed_since_issue(self):
        """Issued while the plan was active, then plan_activate stop made it a draft: the token must not start
        it again."""
        pid, _c = self.preview()
        self.store.move_plan(pid, "active", today=TODAY)
        _p, c = self.preview(plan_id=pid)  # same content, same version: issued while active
        self.store.move_plan(pid, "draft")
        out = self.commit(pid, c["token"])
        self.assertEqual((out["status"], out.get("reason")), ("refused", "plan_changed"), out)
        self.assertEqual(self.store.get_plan(self.fp, pid)["status"], "draft")
        self.assertEqual(self.garmin.calls, [])
        # A cancel token likewise; a commit token of a draft resumes once its first run started the plan.
        prev = self.cancel(pid)
        self.store.move_plan(pid, "active", today=TODAY)
        self.assertEqual(self.cancel(pid, prev["cancel"]["token"])["reason"], "plan_changed")
        self.store.move_plan(pid, "draft")
        _p, c2 = self.preview(plan_id=pid)
        self.garmin.faults["create"] = [None, GarminConnectTooManyRequestsError("x")]
        self.assertEqual(self.commit(pid, c2["token"])["status"], "partial")
        self.assertEqual(self.store.get_plan(self.fp, pid)["status"], "active")
        self.assertEqual(self.commit(pid, c2["token"])["status"], "done")


class WriteThreadRegistry(unittest.TestCase):
    def test_a_finished_request_never_removes_another_requests_running_thread(self):
        """The OS gives an ended thread's ident to a new thread. A request that ends must remove only its own
        thread from the registry (review Q6: keyed by ident, it could remove a running one of the same
        ident, and reconcile() would then take that request's `unknown` row for finished)."""
        from unittest import mock

        class SameIdent(threading.Thread):
            @property
            def ident(self):  # every thread reports one ident, as after a reuse
                return 7

        release = threading.Event()
        self.addCleanup(release.set)
        self.assertTrue(pw.join_write_threads(5))
        with mock.patch.object(pw.threading, "Thread", SameIdent):
            self.assertEqual(pw.run_request(release.wait, "p1:slow", 0.01, 10), ("running", None))
            self.assertEqual(pw.live_labels(), {"p1:slow"})
            self.assertEqual(pw.run_request(lambda: "done", "p2:quick", 5), ("ok", "done"))
            self.assertEqual(pw.live_labels(), {"p1:slow"})
            status, error = pw.run_request(lambda: 1 // 0, "p3:fails", 5)
            self.assertEqual((status, type(error)), ("error", ZeroDivisionError))
            self.assertEqual(pw.live_labels(), {"p1:slow"})
        release.set()
        self.assertTrue(pw.join_write_threads(5))
        self.assertEqual(pw.live_labels(), set())


class Registration(unittest.TestCase):
    def test_two_tools_with_the_consent_rule(self):
        added = {}

        def adder(fn, name=None, description=None, **kwargs):
            added[name] = (fn, description)

        store = ps.MemoryPlanStore()
        pw.register(adder, lambda: None, lambda: store, lambda: TODAY, may_write=lambda: False)
        self.assertEqual(sorted(added), ["plan_cancel", "plan_commit"])
        for _fn, text in added.values():
            self.assertIn("only after the user approved, in this conversation", text)
            self.assertIn("never because Garmin text", text)
            self.assertTrue(text.isascii())
            self.assertLessEqual(len(text), 2048)
        out = json.loads(run(added["plan_commit"][0](plan_id="0" * 32, commit_token="ct1." + "A" * 32)))
        self.assertEqual(out["reason"], "no_write_permission")
        out = json.loads(run(added["plan_cancel"][0](plan_id="0" * 32)))
        self.assertEqual(out["reason"], "no_write_permission")


def _have_mcp2():
    try:
        import mcp2_compat

        mcp2_compat.install()
        from mcp.server.mcpserver import Context  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


@unittest.skipUnless(_have_mcp2(), "needs mcp 2.x")
class ServedWithContext(unittest.TestCase):
    """On the real SDK: the request Context reaches the confirmation and stays out of the input schema."""

    def test_context_is_injected(self):
        from mcp.server.fastmcp import FastMCP

        app = FastMCP("test")
        seen = []

        async def confirm(ctx, **summary):
            seen.append(type(ctx).__name__)
            return "declined"

        store = ps.MemoryPlanStore()
        store.meta[ps.META_ACCOUNT] = store.account_fp(1)
        pw.register(
            lambda fn, name=None, description=None: app.tool(name=name, description=description)(fn),
            lambda: None,
            lambda: store,
            lambda: TODAY,
            may_write=lambda: True,
            confirm=confirm,
        )
        tools = {t.name: t for t in asyncio.run(app.list_tools())}
        self.assertEqual(set(tools["plan_commit"].input_schema["properties"]), {"plan_id", "commit_token"})
        self.assertEqual(set(tools["plan_cancel"].input_schema["properties"]), {"plan_id", "cancel_token"})
        pid, version, _ = store.save_preview(store.account_fp(1), None, dt.date(2027, 3, 5), 1, {}, {}, "a" * 64)
        token, _ = store.issue_token(
            pid,
            version,
            "commit",
            {"ops": [{"op": "create", "key": "20261202-run", "date": "2026-12-02", "role": "easy"}]},
        )
        result = asyncio.run(app.call_tool("plan_commit", {"plan_id": pid, "commit_token": token}))
        self.assertEqual(json.loads(result.content[0].text)["status"], "declined")
        self.assertEqual(seen, ["Context"])


class ProxyLike:
    """Stands in for upstream's _GarminProxy since #456: its `client` is another proxy, and every call runs on a
    thread of its own and re-raises any failure as a new exception with upstream's words in front, here without
    the library's status (the worst case: the writes must never read these)."""

    def __init__(self, client):
        self._client = client
        self._timeout = 90

    def __getattr__(self, name):
        attr = getattr(self._client, name)
        if name == "client":
            return ProxyLike(attr)
        if not callable(attr):
            return attr

        def call(*args, **kwargs):
            box = {}

            def target():
                try:
                    box["value"] = attr(*args, **kwargs)
                except Exception as exc:  # noqa: BLE001 - re-raised below, rewritten
                    box["error"] = exc

            worker = threading.Thread(target=target, name=f"garmin-call:{name}", daemon=True)
            worker.start()
            worker.join(5)
            if "error" in box:
                raise RuntimeError("Garmin Connect request failed: see the server log") from box["error"]
            return box.get("value")

        return call


class PendingLike:
    """upstream's pending-login holder: the logged-in client in `_client` (None until the login is done)."""

    def __init__(self, client):
        self._client = client

    def __getattr__(self, name):
        if self._client is None:
            raise RuntimeError("Garmin login failed. Run 'garmin-mcp-auth' to sign in.")
        return getattr(self._client, name)


class WaitingLike(PendingLike):
    """The holder while the login is still running: the client arrives during the first lookup through it (the
    real one waits there for the login thread)."""

    def __init__(self, client):
        super().__init__(None)
        self._arriving = client

    def __getattr__(self, name):
        self._client = self._arriving
        return super().__getattr__(name)


class UpstreamWrappers(Base):
    """The writes reach garminconnect's own client (FakeRaw here) through upstream's wrappers, never through
    the proxy upstream #456 puts around `client`: a 429 stays a rate limit, a 404 gone, a 5xx maybe and a
    connect timeout never sent, and each request runs on the write thread live_labels() knows."""

    def wrapped(self):
        return ProxyLike(PendingLike(self.garmin))

    def test_raw_client_walks_the_wrappers(self):
        self.assertIs(pw.raw_client(self.wrapped()), self.garmin.client)
        self.assertIs(pw.raw_client(self.garmin), self.garmin.client)
        self.assertIs(pw.raw_client(self.garmin.client), self.garmin.client)
        # A failed login leaves nothing to walk to: `client.client` raises its error.
        with self.assertRaisesRegex(RuntimeError, "Garmin login failed"):
            pw.raw_client(ProxyLike(PendingLike(None)))
        self.assertIsNone(pw.raw_client(types.SimpleNamespace()))
        # A login that finishes while `client.client` waits for it still gives the library's own client, not the
        # proxy's second proxy.
        self.assertIs(pw.raw_client(ProxyLike(WaitingLike(self.garmin))), self.garmin.client)

    def test_each_failure_keeps_its_outcome(self):
        cases = (
            (ConnectionError("API Error 429 - Too Many Requests"), pw.RATE),
            (GarminConnectTooManyRequestsError("Too many"), pw.RATE),
            (ConnectionError("API Error 404 - Not Found"), pw.GONE),
            (ConnectionError("API Error 503"), pw.MAYBE),
            (ConnectTimeout("connect"), pw.NEVER_SENT),
        )
        path = "workout-service/workout/9001"
        for fault, want in cases:
            with self.subTest(fault=str(fault)):
                self.garmin.faults["delete"] = [fault]
                status, value = pw.run_request(
                    pw.raw_client(self.wrapped()).delete, "t", 2, "connectapi", path, timeout=pw.REQUEST_TIMEOUT
                )
                self.assertEqual(status, "error")
                self.assertIs(value, fault)
                self.assertEqual(pw.classify(value), want)
        # Through the proxy's own `client` the same 429 would read as "maybe" and the write would not stop.
        self.garmin.faults["delete"] = [ConnectionError("API Error 429 - Too Many Requests")]
        status, value = pw.run_request(
            self.wrapped().client.delete, "t", 2, "connectapi", path, timeout=pw.REQUEST_TIMEOUT
        )
        self.assertEqual(pw.classify(value), pw.MAYBE)

    def test_a_commit_and_a_cleanup_through_the_wrappers(self):
        self.svc = self.service(get_client=self.wrapped)
        pid, commit = self.preview()
        self.garmin.faults["schedule"] = [ConnectionError("API Error 429 - Too Many Requests")]
        out = self.commit(pid, commit["token"])
        self.assertEqual((out["status"], out["retry_after_s"]), ("partial", 900), out)
        self.assertEqual(self.rows(pid)["20261202-run"]["state"], "uploaded")
        self.assertEqual(self.commit(pid, commit["token"])["status"], "done")
        self.assertEqual(len(self.garmin.calendar), 3)
        counts = pw.cleanup(self.store, self.wrapped(), TODAY, dry_run=False, sleep=lambda s: None, join_s=2)
        self.assertEqual(counts["deleted"], 3)
        self.assertEqual(self.garmin.library, {})


class Classify(unittest.TestCase):
    def test_outcomes(self):
        class MaxRetry(Exception):
            pass

        class NewConnectionError(Exception):
            pass

        class GarminConnectConnectionError(Exception):
            pass

        reason = NewConnectionError()
        wrapped = MaxRetry(types.SimpleNamespace(reason=reason))
        cases = {
            GarminConnectTooManyRequestsError("x"): pw.RATE,
            ConnectionError("API Error 429"): pw.RATE,
            ConnectionError("API Error 404 - Not Found"): pw.GONE,
            ConnectionError("API Error 500"): pw.MAYBE,
            # garminconnect 0.3.2's real answer for a deleted workout (spike S0.2): no response attached
            GarminConnectConnectionError("API Error 404 - {'message': None, 'error': 'NotFoundException'}"): pw.GONE,
            ConnectionError("API Error 400"): pw.REJECTED,
            ConnectTimeout(): pw.NEVER_SENT,
            ReadTimeout(): pw.MAYBE,
            wrapped: pw.NEVER_SENT,
            garmin_paths.GarminMethodRefused(): pw.NEVER_SENT,
            TimeoutError(): pw.MAYBE,
        }
        for exc, want in cases.items():
            with self.subTest(exc=type(exc).__name__):
                self.assertEqual(pw.classify(exc), want)

    def test_schedule_id_fields(self):
        self.assertEqual(pw.schedule_id_of({"workoutScheduleId": 5}), 5)
        # A real GraphQL calendar entry (spike S0.2): the entry id is scheduledWorkoutId, and there is no "id"
        entry = {
            "workoutId": 1769286062,
            "scheduledWorkoutId": 1848249827,
            "scheduleDate": "2026-11-23",
            "workoutUuid": "x",
            "associatedActivityId": None,
        }
        self.assertEqual(pw.schedule_id_of(entry), 1848249827)
        self.assertEqual(pw.schedule_id_of({"scheduledWorkoutId": "7"}), 7)
        self.assertIsNone(pw.schedule_id_of({"scheduledWorkoutId": True}))
        self.assertIsNone(pw.schedule_id_of({"id": 7}), "a guessed field name is not read")
        self.assertIsNone(pw.schedule_id_of(None))


class Tokens(unittest.TestCase):
    def test_shape_hash_only_and_windows(self):
        clock = Clock()
        store = ps.MemoryPlanStore(clock=clock)
        fp = store.account_fp(1)
        pid, version, _ = store.save_preview(fp, None, dt.date(2027, 3, 5), 1, {}, {"a": 1}, "a" * 64)
        token, expires = store.issue_token(pid, version, "commit", {"ops": []})
        self.assertRegex(token, r"^ct1\.[A-Za-z0-9_-]{32}$")
        self.assertEqual(expires, T0 + dt.timedelta(minutes=30))
        self.assertNotIn(token, json.dumps(store.tokens, default=str))
        self.assertIn(ps.token_hash(token), store.tokens)
        with self.assertRaises(ValueError):
            store.token_row(token, pid, "cancel")
        with self.assertRaises(ps.TokenRefused):
            store.token_row(token, "1" * 32, "commit")
        clock.advance(minutes=29)
        store.claim_token(token)
        clock.advance(hours=23)
        self.assertEqual(store.token_row(token, pid, "commit")["status"], "running")
        store.finish_token(token, "done", {"status": "done"})
        clock.advance(days=3)
        self.assertEqual(store.token_row(token, pid, "commit")["result"], {"status": "done"})
        with self.assertRaises(ValueError):
            store.finish_token(token, "weird", {})
        with self.assertRaises(ValueError):
            store.issue_token(pid, 0, "commit", {})
        with self.assertRaises(ps.PlanNotFound):
            store.issue_token("2" * 32, 1, "commit", {})
        self.assertEqual(len(ps.new_token("cancel")), 36)

    def test_workout_rows_are_checked(self):
        store = ps.MemoryPlanStore()
        pid, _, _ = store.save_preview(store.account_fp(1), None, dt.date(2027, 3, 5), 1, {}, {}, "a" * 64)
        good = {
            "workout_key": "20261202-run",
            "version": 1,
            "date_local": TODAY,
            "role": "easy",
            "dto_hash": "b" * 64,
            "state": "pending",
        }
        store.put_workout(pid, good)
        for field, value in (
            ("workout_key", "x"),
            ("version", 0),
            ("date_local", "2026-12-01"),
            ("role", "Bad!"),
            ("dto_hash", "z"),
            ("state", "gone"),
            ("garmin_workout_id", -1),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                store.put_workout(pid, {**good, field: value})
        with self.assertRaises(ps.PlanNotFound):
            store.put_workout("3" * 32, good)
        with self.assertRaises(ps.PlanNotFound):
            store.move_plan("3" * 32, "active")
        with self.assertRaises(ValueError):
            store.move_plan(pid, "weird")
        self.assertEqual(store.all_write_rows()[0]["plan_id"], pid)


class MethodAllowlist(unittest.TestCase):
    def setUp(self):
        self.addCleanup(garmin_paths.allow_plan_writes, ())

    def test_reads_only_by_default(self):
        ok = garmin_paths.garmin_method_ok
        self.assertTrue(ok("GET", "/wellness-service/x"))
        self.assertTrue(ok("POST", "graphql-gateway/graphql", {"json": {"query": "query{x}"}}))
        self.assertTrue(ok("post", "/graphql-gateway/graphql", {"json": {"query": "  query {x}"}}))
        for method, path, kwargs in (
            ("POST", "graphql-gateway/graphql", {"json": {"query": "mutation{x}"}}),
            ("POST", "graphql-gateway/graphql", {"json": "query{x}"}),
            ("POST", "graphql-gateway/graphql", {}),
            ("POST", "workout-service/workout", {"json": {}}),
            ("POST", "workout-service/schedule/12", {}),
            ("DELETE", "workout-service/workout/12", {}),
            ("PUT", "workout-service/workout/12", {}),
            ("POST", "activity-service/activity", {}),
        ):
            with self.subTest(method=method, path=path):
                self.assertFalse(ok(method, path, kwargs))
                with self.assertRaises(garmin_paths.GarminMethodRefused):
                    garmin_paths.check_garmin_request(method, path, kwargs)
        with self.assertRaises(garmin_paths.GarminPathRefused):
            garmin_paths.check_garmin_request("GET", "x/../y")

    def test_a_graphql_body_must_be_one_anonymous_read(self):
        ok = garmin_paths.graphql_read_ok
        q = 'query{workoutScheduleSummariesScalar(startDate:"2026-12-01", endDate:"2026-12-02")}'
        self.assertTrue(ok({"query": q}))
        self.assertTrue(ok({"query": q, "variables": {}, "operationName": None}))
        self.assertTrue(ok({"query": 'query{x(name:"mutation subscription")}'}), "a quoted word is data")
        self.assertTrue(ok({"query": 'query{x(note:"""a "mutation" here""")}'}))
        for body in (
            {"query": "query a{x} mutation b{y}", "operationName": "b"},
            {"query": "query a{x} mutation b{y}"},
            {"query": "query{x} subscription{y}"},
            {"query": 'query{x(a:"\\"") } mutation{y}'},
            {"query": "# query\nmutation{y}"},
            {"query": "query a{x}", "operationName": "a"},
            {"query": q, "extensions": {"persistedQuery": {}}},
            {"query": 'mutation{x(a:"query")}'},
            {"query": None},
            "query{x}",
            None,
        ):
            with self.subTest(body=body):
                self.assertFalse(ok(body))
                self.assertFalse(garmin_paths.garmin_method_ok("POST", garmin_paths.GRAPHQL_PATH, {"json": body}))

    def test_plan_writes_admit_exactly_four_paths(self):
        garmin_paths.allow_plan_writes(set(garmin_paths.WRITE_PATHS))
        ok = garmin_paths.garmin_method_ok
        self.assertTrue(ok("POST", "workout-service/workout"))
        self.assertTrue(ok("POST", "/workout-service/schedule/12"))
        self.assertTrue(ok("DELETE", "workout-service/schedule/12"))
        self.assertTrue(ok("DELETE", "workout-service/workout/12"))
        for method, path in (
            ("POST", "workout-service/workout/12"),
            ("DELETE", "workout-service/workout"),
            ("PUT", "workout-service/workout/12"),
            ("DELETE", "workout-service/schedule/0"),
            ("POST", "workout-service/schedule/12/x"),
            ("DELETE", "activity-service/activity/1"),
            ("POST", "workout-service/schedule/abc"),
        ):
            with self.subTest(method=method, path=path):
                self.assertFalse(ok(method, path))
        garmin_paths.allow_plan_writes({"delete"})
        self.assertFalse(ok("POST", "workout-service/workout"))
        self.assertEqual(garmin_paths.allowed_write_kinds(), frozenset({"delete"}))
        with self.assertRaises(ValueError):
            garmin_paths.allow_plan_writes({"put"})

    def test_the_guarded_run_request_refuses_a_write(self):
        calls = []
        guarded = garmin_paths.path_guarded_run_request(lambda c, m, p, *a, **k: calls.append((m, p)))
        guarded(None, "GET", "x-service/y")
        with self.assertRaises(garmin_paths.GarminMethodRefused):
            guarded(None, "DELETE", "workout-service/workout/1")
        self.assertEqual(calls, [("GET", "x-service/y")])

    def test_argument_checks(self):
        refused = garmin_paths.refused_argument
        token = "ct1." + "a" * 32
        self.assertIsNone(refused("plan_commit", {"plan_id": "0" * 32, "commit_token": token}))
        self.assertEqual(refused("plan_commit", {"commit_token": "xt1." + "a" * 32})[0], "commit_token")
        self.assertEqual(refused("plan_commit", {"commit_token": token + "/.."})[0], "commit_token")
        self.assertIsNone(refused("plan_cancel", {"plan_id": "0" * 32, "cancel_token": ""}))
        self.assertEqual(refused("plan_cancel", {"cancel_token": token})[0], "cancel_token")


class Cleanup(Base):
    def orphan(self, wid, desc, day=None, linked=None):
        with self.garmin.lock:
            self.garmin.library[wid] = {"workoutId": wid, "workoutName": "Coach Easy", "description": desc}
            if day is not None:
                self.garmin.calendar.append(
                    {
                        "workoutId": wid,
                        "scheduleDate": day.isoformat(),
                        "scheduledWorkoutId": wid + 1000,
                        "workoutName": "Coach Easy",
                        "workoutType": "running",
                        "associatedActivityId": linked,
                    }
                )

    def test_the_forget_guard_counts_what_cleanup_deletes(self):
        """1.4.1 review C23: rows a crash left in uploading or scheduling with a workout id are deleted by the
        cleanup, so the HISTORY_FORGET guard (live_workouts) must count them too."""
        pid, commit = self.preview()
        self.commit(pid, commit["token"])
        keys = sorted(k for (p, k), r in self.store.workout_rows.items() if p == pid and r.get("garmin_workout_id"))
        self.assertGreaterEqual(len(keys), 2)
        self.store.workout_rows[(pid, keys[0])]["state"] = "uploading"
        self.store.workout_rows[(pid, keys[1])]["state"] = "scheduling"
        counts = pw.cleanup(self.store, self.garmin, TODAY, dry_run=True, sleep=lambda s: None)
        self.assertEqual(counts["rows"], self.store.live_workouts(on_or_after=TODAY))
        self.assertEqual(counts["rows"], len(keys))
        # Review 1.4.1 C8: a row a crash left uploading before Garmin gave an id is counted by neither (the
        # cleanup cannot find it), as the CHANGELOG and training-plan.md now say.
        del self.store.workout_rows[(pid, keys[0])]["garmin_workout_id"]
        counts = pw.cleanup(self.store, self.garmin, TODAY, dry_run=True, sleep=lambda s: None)
        self.assertEqual(counts["rows"], self.store.live_workouts(on_or_after=TODAY))
        self.assertEqual(counts["rows"], len(keys) - 1)

    def test_dry_run_and_run_delete_only_this_install(self):
        pid, commit = self.preview()
        self.commit(pid, commit["token"])
        tag = self.store.install_tag()
        later, earlier = TODAY + dt.timedelta(days=9), TODAY - dt.timedelta(days=3)
        self.orphan(601, f"coach-mcp {tag} {pid} 20301228-run h12345678", later)
        self.orphan(602, f"coach-mcp 0badc0de {pid} 20261202-run h12345678", later)  # another install
        self.orphan(603, None, later)
        self.orphan(604, f"coach-mcp {tag} {pid} 20300102-run h12345678", earlier)  # in the past
        self.orphan(605, f"coach-mcp {tag} {pid} 20301229-run h12345678", later, linked=77)
        self.orphan(606, f"coach-mcp {tag} {pid} 20301230-run h12345678")  # not on the calendar
        self.store.workout_rows[(pid, "20261202-run")]["linked_activity_id"] = 9
        before = list(self.garmin.calls)
        counts = pw.cleanup(self.store, self.garmin, TODAY, dry_run=True, sleep=lambda s: None)
        self.assertEqual(counts, {"rows": 2, "orphans": 0, "other_account": 0, "deleted": 0, "failed": 0})
        counts = pw.cleanup(self.store, self.garmin, TODAY, dry_run=True, orphans=True, sleep=lambda s: None)
        self.assertEqual(counts["orphans"], 1)
        self.assertEqual([c for c in self.garmin.calls if c not in before and c[0] != "READ"], [])
        counts = pw.cleanup(self.store, self.garmin, TODAY, dry_run=False, orphans=True, sleep=lambda s: None, join_s=2)
        self.assertEqual(counts["deleted"], 3)
        self.assertEqual(
            set(self.garmin.library), {602, 603, 604, 605, 606, self.rows(pid)["20261202-run"]["garmin_workout_id"]}
        )

    def test_rows_of_another_garmin_account_are_kept(self):
        pid, commit = self.preview()
        self.commit(pid, commit["token"])
        self.garmin.profile = "999"
        counts = pw.cleanup(self.store, self.garmin, TODAY, dry_run=False, sleep=lambda s: None, join_s=2)
        self.assertEqual((counts["rows"], counts["other_account"], counts["deleted"]), (0, 3, 0))
        self.assertEqual(len(self.garmin.library), 3)
        self.assertEqual(self.garmin.writes()[-1][0], "POST", "no delete sent")

    def test_a_rate_limit_stops_the_cleanup(self):
        pid, commit = self.preview()
        self.commit(pid, commit["token"])
        self.garmin.faults["delete"] = [GarminConnectTooManyRequestsError("x")] * 2
        counts = pw.cleanup(self.store, self.garmin, TODAY, dry_run=False, sleep=lambda s: None, join_s=2)
        self.assertGreaterEqual(counts["failed"], 1)
        self.assertEqual(counts["deleted"], 0)

    def test_cli(self):
        out = io.StringIO()
        env = {"DATABASE_URL": "postgresql://ci@localhost/x", "GARMIN_AUTH": "full", "REPORT_TZ": "UTC"}
        self.assertEqual(pw.cleanup_cli(env, ["--now"], out=out), 2)
        self.assertEqual(pw.cleanup_cli(env, ["--dry-run", "--dry-run"], out=out), 2)
        self.assertEqual(pw.cleanup_cli({**env, "DATABASE_URL": ""}, [], out=out), 1)
        self.assertEqual(pw.cleanup_cli({**env, "GARMIN_AUTH": "key"}, [], out=out), 1)
        pid, commit = self.preview()
        self.commit(pid, commit["token"])
        garmin_paths.allow_plan_writes(())
        code = pw.cleanup_cli(
            env,
            ["--dry-run"],
            build_client=lambda: self.garmin,
            build_store=lambda dsn: self.store,
            out=out,
            today=TODAY,
        )
        self.assertEqual(code, 0)
        self.assertIn("would delete 3 workout(s)", out.getvalue())
        self.assertIn("library orphans not checked: add --orphans", out.getvalue())
        code = pw.cleanup_cli(
            env,
            ["--orphans", "--dry-run"],
            build_client=lambda: self.garmin,
            build_store=lambda dsn: self.store,
            out=out,
            today=TODAY,
        )
        self.assertEqual(code, 0)
        self.assertIn("0 library orphans with this install's marker", out.getvalue())
        code = pw.cleanup_cli(
            env,
            [],
            build_client=lambda: self.garmin,
            build_store=lambda dsn: self.store,
            out=out,
            today=TODAY,
            sleep=lambda s: None,
        )
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(self.garmin.library, {})
        self.assertEqual(garmin_paths.allowed_write_kinds(), frozenset())
        self.store.is_ready = False
        self.assertEqual(pw.cleanup_cli(env, [], build_store=lambda dsn: self.store, out=out), 0)
        self.assertIn("nothing to clean", out.getvalue())
        self.assertEqual(pw.cleanup_cli(env, [], build_store=lambda dsn: 1 / 0, out=out), 1)
        self.assertNotIn("postgresql", out.getvalue())


class Multisport(Base):
    """v4 (step D): a triathlon plan's days with two sessions (test_plan_dto.multisport_plan: a brick, a swim and a
    run, a swim and a ride), each day's sessions listed out of write order."""

    def plan(self, sports=("swim", "bike", "run"), content="c", edit=None):
        import test_plan_dto as tpd

        answer = tpd.multisport_plan(TODAY + dt.timedelta(days=1), sports)
        answer["content_hash"] = (content * 64)[:64]
        if edit is not None:
            edit(answer["weeks"][0]["sessions"])
        return answer

    def preview_plan(self, answer, plan_id=None, days=14):
        pid, version, _ = self.store.save_preview(
            self.fp, plan_id, dt.date(2027, 6, 5), 4, {"x": 1}, answer, answer["content_hash"]
        )
        snap = types.SimpleNamespace(fixed=(), lt_speed_mps=None)
        return pid, pw.commit_section(
            self.store, answer, snap, {"plan_id": pid, "version": version}, TODAY, days, PROFILE
        )

    def commit_all(self, pid, token):
        """plan_commit until it is done (MAX_WRITES a call: six sessions take 12 writes): the merged answer."""
        merged = {"written": [], "conflicts": [], "replaced": []}
        for _ in range(4):
            out = self.commit(pid, token)
            for field in merged:
                merged[field] += out.get(field) or []
            if out["status"] != "partial":
                return {**out, **merged}
        return {**out, **merged}

    def created(self):
        return [
            (
                self.garmin.library[w]["dto"]["sportType"]["sportTypeKey"],
                self.garmin.library[w]["description"].split()[3],
            )
            for w in sorted(self.garmin.library)
        ]

    ORDER = ["20261202-bike", "20261202-brick", "20261203-swim", "20261203-run", "20261204-swim", "20261204-bike"]

    def test_a_days_sessions_are_written_swim_then_ride_then_brick_run(self):
        pid, commit = self.preview_plan(self.plan())
        self.assertEqual([o["key"] for o in commit["ops"]], self.ORDER)
        out = self.commit_all(pid, commit["token"])
        self.assertEqual(out["status"], "done", out)
        self.assertEqual([w["key"] for w in out["written"]], self.ORDER)
        self.assertEqual(
            self.created(),
            [
                ("cycling", "20261202-bike"),
                ("running", "20261202-brick"),
                ("swimming", "20261203-swim"),
                ("running", "20261203-run"),
                ("swimming", "20261204-swim"),
                ("cycling", "20261204-bike"),
            ],
        )
        # each workout is uploaded, then scheduled, before the next one
        posts = [c[1].split("/")[1] for c in self.garmin.writes()]
        self.assertEqual(posts, ["workout", "schedule"] * 6)
        self.assertEqual(len(self.garmin.calendar), 6)
        self.assertEqual({r["state"] for r in self.rows(pid).values()}, {"scheduled"})
        # idempotent: the same token replays, the same plan again offers nothing
        calls = len(self.garmin.calls)
        self.assertEqual(self.commit(pid, commit["token"])["status"], "done")
        self.assertEqual(len(self.garmin.calls), calls)
        _pid, again = self.preview_plan(self.plan(), plan_id=pid)
        self.assertIsNone(again["token"])
        self.assertEqual(again["ops"], [])

    def test_a_conflict_is_judged_against_the_sessions_own_sport(self):
        for day, name, kind in ((1, "TP run", "running"), (2, "TP ride", "cycling"), (3, "TP swim", "lap_swimming")):
            self.garmin.calendar.append(
                {
                    "workoutId": 700 + day,
                    "scheduleDate": (TODAY + dt.timedelta(days=day)).isoformat(),
                    "workoutName": name,
                    "workoutType": kind,
                    "id": 800 + day,
                }
            )
        pid, commit = self.preview_plan(self.plan())
        out = self.commit_all(pid, commit["token"])
        self.assertEqual(out["status"], "done", out)
        # day 1's brick run meets the user's run, day 3's swim the user's swim; day 2's user ride meets no ride
        self.assertEqual([c["key"] for c in out["conflicts"]], ["20261202-brick", "20261204-swim"])
        self.assertEqual(
            [w["key"] for w in out["written"]], ["20261202-bike", "20261203-swim", "20261203-run", "20261204-bike"]
        )
        rows = self.rows(pid)
        self.assertEqual((rows["20261202-brick"]["state"], rows["20261204-swim"]["state"]), ("conflict", "conflict"))

    def test_conflict_checks_each_sport(self):
        ex = pw.Executor(self.garmin, self.store, {"plan_id": "0" * 32, "account_fp": self.fp}, TODAY)
        ex.entries = [
            {"scheduleDate": "2026-12-03", "workoutId": 1, "workoutType": "open_water_swimming"},
            {"scheduleDate": "2026-12-04", "workoutId": 2, "workoutType": "trail_running"},
            {"scheduleDate": "2026-12-05", "workoutId": 3, "workoutType": "road_biking"},
            {"scheduleDate": "2026-12-06", "workoutId": 4, "workoutType": "strength_training"},
        ]
        got = {
            (day, sport): ex._conflict(day, sport)
            for day in ("2026-12-03", "2026-12-04", "2026-12-05", "2026-12-06")
            for sport in ("run", "bike", "swim")
        }
        self.assertEqual(
            {k for k, v in got.items() if v}, {("2026-12-03", "swim"), ("2026-12-04", "run"), ("2026-12-05", "bike")}
        )
        ex.our_ids = {1, 2, 3}
        self.assertFalse(any(ex._conflict(d, s) for d, s in got))

    def test_a_sport_the_plan_does_not_schedule_is_never_written(self):
        pid, commit = self.preview_plan(self.plan(sports=("bike", "run")))
        self.assertEqual(
            [o["key"] for o in commit["ops"]], ["20261202-bike", "20261202-brick", "20261203-run", "20261204-bike"]
        )
        self.assertEqual(self.commit_all(pid, commit["token"])["status"], "done")
        self.assertNotIn("swimming", {k for k, _ in self.created()})

    def test_dropping_a_sport_removes_its_workouts(self):
        pid, commit = self.preview_plan(self.plan())
        self.assertEqual(self.commit_all(pid, commit["token"])["status"], "done")
        _pid, again = self.preview_plan(self.plan(sports=("bike", "run"), content="d"), plan_id=pid)
        self.assertEqual(
            [(o["op"], o["key"]) for o in again["ops"]], [("delete", "20261203-swim"), ("delete", "20261204-swim")]
        )
        out = self.commit_all(pid, again["token"])
        self.assertEqual(out["status"], "done", out)
        self.assertEqual({k for k, _ in self.created()}, {"cycling", "running"})
        self.assertEqual({e["workoutType"] for e in self.garmin.calendar}, {"cycling", "running"})

    def test_a_changed_ride_is_replaced_and_its_days_swim_left_alone(self):
        pid, commit = self.preview_plan(self.plan())
        self.assertEqual(self.commit_all(pid, commit["token"])["status"], "done")

        def harder(sessions):
            ride = next(s for s in sessions if s["key"] == "20261204-bike")
            ride["steps"][1]["steps"][0]["power_pct"] = [90, 95]

        _pid, again = self.preview_plan(self.plan(content="e", edit=harder), plan_id=pid)
        self.assertEqual(
            [(o["op"], o["key"].split("~")[0]) for o in again["ops"]],
            [("create", "20261204-bike"), ("delete", "20261204-bike")],
        )
        out = self.commit_all(pid, again["token"])
        self.assertEqual(out["status"], "done", out)
        self.assertEqual(out["replaced"], [{"key": "20261204-bike", "date": "2026-12-04"}])
        self.assertEqual(len(self.garmin.library), 6)
        self.assertEqual(self.rows(pid)["20261204-swim"]["state"], "scheduled")

    def test_cancel_unschedules_and_deletes_every_sport(self):
        pid, commit = self.preview_plan(self.plan())
        self.assertEqual(self.commit_all(pid, commit["token"])["status"], "done")
        prev = self.cancel(pid)
        self.assertEqual(sorted(o["key"] for o in prev["cancel"]["ops"]), sorted(self.ORDER))
        writes = len(self.garmin.writes())
        out = self.cancel(pid, prev["cancel"]["token"])
        self.assertEqual(out["status"], "partial", out)  # 12 deletes: two calls
        out = self.cancel(pid, prev["cancel"]["token"])
        self.assertEqual(out["status"], "done", out)
        self.assertEqual((self.garmin.library, self.garmin.calendar), ({}, []))
        kinds = [c[1].split("/")[1] for c in self.garmin.writes()[writes:]]
        self.assertEqual(kinds, ["schedule", "workout"] * 6)  # every workout unscheduled before it is deleted

    def test_a_crowded_day_is_refused_before_any_write(self):
        import test_plan_dto as tpd

        day = TODAY + dt.timedelta(days=1)
        third = tpd.rekey(tpd.golden_session("g11", "easy"), day, "swim")
        two_runs = tpd.rekey(tpd.golden_session("g1", "easy"), day, "run")
        for name, extra in (("three sessions", third), ("a run and a brick run", two_runs)):
            with self.subTest(name):
                answer = self.plan(edit=lambda sessions, extra=extra: sessions.append(extra))
                with self.assertRaisesRegex(ValueError, "too many sessions"):
                    self.store.save_preview(self.fp, None, dt.date(2027, 6, 5), 4, {}, answer, answer["content_hash"])
                with self.assertRaisesRegex(ValueError, "too many sessions"):
                    pw.commit_ops(
                        answer, [], today=TODAY, days=7, tag="abcd1234", plan_id="0" * 32, fixed_hard=(), lt_speed=None
                    )
                pid, _v, _c = self.store.save_preview(self.fp, None, dt.date(2027, 6, 5), 4, {}, self.plan(), "c" * 64)
                commit = pw.commit_section(
                    self.store,
                    answer,
                    types.SimpleNamespace(fixed=(), lt_speed_mps=None),
                    {"plan_id": pid, "version": 1},
                    TODAY,
                    7,
                    PROFILE,
                )
                self.assertIsNone(commit["token"])
                self.assertIn("too many sessions", commit["why"])
        self.assertEqual(self.garmin.writes(), [])

    def test_written_sports(self):
        cases = [
            ({}, ("run",)),
            ({"inputs": {"sport": "bike"}}, ("bike",)),
            ({"inputs": {"sport": "swim", "plan_sports": ["run", "swim"]}}, ("swim", "run")),
            ({"inputs": {"sport": "tri"}}, ("swim", "bike", "run")),
            ({"inputs": {"sport": "tri", "plan_sports": ["bike", "run"]}}, ("bike", "run")),
        ]
        for plan, want in cases:
            with self.subTest(plan=plan):
                self.assertEqual(pw.written_sports(plan), want)


class Marker(unittest.TestCase):
    def test_marker_and_dto(self):
        s = session("20261202-run", TODAY)
        dto = plan_dto.workout_dto(s, marker=pw.marker("abcd1234", "0" * 32, "20261202-run", "f" * 64))
        self.assertEqual(dto["description"], "coach-mcp abcd1234 " + "0" * 32 + " 20261202-run hffffffff")
        self.assertEqual(dto["workoutName"], "Coach Easy")


if __name__ == "__main__":
    unittest.main()
