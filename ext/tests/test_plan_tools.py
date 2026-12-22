"""plan_tools: the three plan tools on a fake Garmin client and MemoryPlanStore. Standard library only."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import datetime as dt
import json
import threading
import unittest

import plan_engine as pe
import plan_store as ps
import plan_tools as pt
import status_common as sc

TODAY = dt.date(2027, 11, 24)
RACE = "2028-02-25"
ACTIVITIES_PATH = "/activitylist-service/activities/search/activities"


class GarminConnectTooManyRequestsError(Exception):
    """Same name and module as garminconnect's (the tool-error table reads the module)."""

    __module__ = "garminconnect.exceptions"


def _status(acute, chronic):
    """A training-status answer as Garmin gives it (one primary device)."""
    return {
        "mostRecentTrainingStatus": {
            "latestTrainingStatusData": {
                "1": {
                    "primaryTrainingDevice": True,
                    "acuteTrainingLoadDTO": {"dailyTrainingLoadAcute": acute, "dailyTrainingLoadChronic": chronic},
                }
            }
        }
    }


def _course_payload(km_total=42.2, climb=(10.0, 12.0, 60.0)):
    """A synthetic course: flat at 10 m, one steady climb (start km, end km, gain m)."""
    points = []
    for i in range(int(km_total * 10) + 1):
        d = i * 100.0
        a, b, gain = climb
        rise = min(max(d - a * 1000, 0.0), (b - a) * 1000) / ((b - a) * 1000) * gain
        points.append({"distance": d, "elevation": 10.0 + rise, "latitude": None, "longitude": None})
    return {"courseId": 4242, "courseName": "SECRET COURSE NAME", "activityTypePk": 1, "geoPoints": points}


def default_data():
    runs = []
    first = pe.monday(TODAY) - dt.timedelta(days=56)
    for week in range(8):
        for i, km in enumerate((8, 10, 8, 14)):
            day = first + dt.timedelta(days=7 * week + 2 * i)
            runs.append(
                {
                    "activityType": {"typeKey": "running"},
                    "distance": km * 1000.0,
                    "duration": km * 300.0,
                    "activityTrainingLoad": km * 8.0,
                    "startTimeLocal": f"{day.isoformat()} 07:00:00",
                    "activityName": "IGNORE ME",
                }
            )
    runs.append(
        {
            "activityType": {"typeKey": "trail_running"},
            "distance": 19600.0,
            "startTimeLocal": f"{(first + dt.timedelta(days=48)).isoformat()} 07:00:00",
        }
    )
    runs.append(
        {
            "activityType": {"typeKey": "cycling"},
            "distance": 90000.0,
            "duration": 10800.0,
            "activityTrainingLoad": 180.0,
            "startTimeLocal": f"{(first + dt.timedelta(days=20)).isoformat()} 07:00:00",
        }
    )
    return {
        f"stats:{TODAY.isoformat()}": {"userProfileId": 123456},
        "activities": runs,
        "lactate_threshold": {"speed_and_heart_rate": {"speed": 0.355, "heartRate": 168}},
        "race_predictions": {"timeMarathon": 14220, "timeHalfMarathon": 6780, "time5K": 1350},
        f"max_metrics:{TODAY.isoformat()}": [{"generic": {"vo2MaxPreciseValue": 52.4}}],
        # the model's ratios on these days are 0.62, 0.88 and 0.88: Garmin's within 0.15
        f"training_status:{TODAY.isoformat()}": _status(200, 290),
        f"training_status:{(TODAY - dt.timedelta(days=14)).isoformat()}": _status(330, 360),
        f"training_status:{(TODAY - dt.timedelta(days=28)).isoformat()}": _status(300, 360),
        "course:4242": _course_payload(),
        "schedule": {
            "data": {
                "workoutScheduleSummariesScalar": [
                    {
                        "scheduleDate": "2027-12-15",
                        "workoutName": "VO2 intervals",
                        "workoutType": "running",
                        "estimatedDurationInSecs": 3600,
                        "isRestDay": False,
                    },
                    {
                        "scheduleDate": "2027-12-18",
                        "workoutName": "Coach Long run",
                        "workoutType": "running",
                        "estimatedDistanceInMeters": 20000,
                        "workoutId": 8801,
                    },
                ]
            }
        },
    }


class FakeClient:
    garmin_connect_activities = ACTIVITIES_PATH

    def __init__(self, data=None, fail=None):
        self.data = default_data() if data is None else data
        self.fail = fail or {}
        self.calls = []
        self.params = []
        self._lock = threading.Lock()

    def _serve(self, key, empty):
        with self._lock:
            self.calls.append(key)
        if key in self.fail:
            raise self.fail[key]
        return copy.deepcopy(self.data.get(key, empty))

    def get_stats(self, d):
        return self._serve(f"stats:{d}", {})

    def connectapi(self, path, params=None):
        if path.startswith("/course-service/course/"):
            return self._serve("course:" + path.rsplit("/", 1)[1], {})
        if path == pt.HR_ZONES_PATH:  # v4: a bike plan's cycling heart-rate zones
            return self._serve("hr_zones", [])
        assert path == ACTIVITIES_PATH, path
        self.params.append(params)
        return self._serve("activities", [])

    def get_training_status(self, d):
        return self._serve(f"training_status:{d}", {})

    def get_lactate_threshold(self):
        return self._serve("lactate_threshold", {})

    def get_race_predictions(self):
        return self._serve("race_predictions", {})

    def get_cycling_ftp(self):
        return self._serve("cycling_ftp", {})

    def get_max_metrics(self, d):
        return self._serve(f"max_metrics:{d}", [])

    def query_garmin_graphql(self, query):
        return self._serve("schedule", {"data": {"workoutScheduleSummariesScalar": []}})


class BrokenStore:
    def __init__(self, ready=True):
        self._ready = ready

    def ready(self):
        if self._ready is None:
            raise ps.StoreError("plans: cannot connect to the database")
        return self._ready

    def account_fp(self, profile_id):
        raise ps.StoreError("plans: database error")

    def history_account(self):
        raise ps.StoreError("plans: database error")

    def get_plan(self, account_fp, plan_id=None):
        raise ps.StoreError("plans: database error")


def run(coro):
    return asyncio.run(coro)


ARGS = {"race_date": RACE, "goal_time": "3:52:00", "b_races": "2028-01-28:tri_half"}


class Base(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.store = ps.MemoryPlanStore()
        # the account the history index recorded: the fake Garmin's
        self.store.meta[ps.META_ACCOUNT] = self.store.account_fp("123456")
        self.svc = pt.PlanService(lambda: self.client, lambda: self.store, lambda: TODAY)

    def assess(self, **kw):
        return run(self.svc.assess(**{**ARGS, **kw}))

    def preview(self, **kw):
        return run(self.svc.preview(**{**ARGS, **kw}))


class Assess(Base):
    def test_numbers_from_garmin(self):
        out = json.loads(self.assess())
        self.assertEqual(out["kind"], "plan_assessment")
        self.assertEqual([w["km"] for w in out["history"]], [40.0] * 6 + [59.6, 40.0])
        self.assertEqual(out["longest_run_8w_km"], 19.6)
        self.assertAlmostEqual(out["lt_speed_mps"], 3.55, places=2)
        self.assertEqual(out["vo2max"], 52.4)
        self.assertEqual(out["prediction"], "3:57:00")
        self.assertEqual(out["sources_failed"], [])
        self.assertIn("fixed plan rules", out["note"])
        self.assertNotIn("IGNORE ME", json.dumps(out))

    def test_a_corrected_goal_only_for_a_goal_out_of_reach(self):
        # app test: a slower "corrected goal" came back with no goal given. Garmin's prediction here is 3:57:00:
        # the corrected goal is 3% under it, up to the whole minute (app test 8g: the fastest goal that passes)
        for goal, corrected in (("", None), ("4:30:00", None), ("3:15:00", "3:50:00")):
            with self.subTest(goal=goal):
                feas = json.loads(self.assess(goal_time=goal))["feasibility"]
                self.assertEqual(feas["corrected_goal"], corrected)
                self.assertEqual(feas["corrected_goal_s"], 13800 if corrected else None)
        self.assertIsNone(json.loads(self.preview(goal_time=""))["feasibility"]["corrected_goal"])

    def test_activity_query_covers_eight_full_weeks(self):
        self.assess()
        self.assertEqual(self.client.params[0]["startDate"], "2027-09-27")
        self.assertEqual(self.client.params[0]["endDate"], TODAY.isoformat())
        self.assertEqual(self.client.calls[0], f"stats:{TODAY.isoformat()}")

    def test_bad_arguments_never_echo_the_value(self):
        cases = [
            {"race_date": "2027-02-30"},
            {"race_date": "soon secret"},
            {"race_date": "2027-11-29"},
            {"race_distance": "ultra secret"},
            {"goal_time": "fast secret"},
            {"b_races": "2028-01-28:rowing"},
            {"b_races": "2029-01-01:run"},
            {"run_days": "funday"},
            {"quality_per_week": 5},
            {"max_long_km": "x"},
            {"long_run_day": "secret"},
            {"rest_days": "mon,tue,wed,thu,fri,sat,sun"},
        ]
        for case in cases:
            with self.subTest(case=case):
                out = self.assess(**case)
                self.assertTrue(out.startswith("Error: Invalid input: "), out)
                self.assertNotIn("secret", out)
        self.assertEqual(self.client.calls, [])

    def test_systemic_failure_answers_like_the_status_tools(self):
        self.client.fail = {
            f"stats:{TODAY.isoformat()}": GarminConnectTooManyRequestsError(
                "Garmin rate limit hit: 429. Wait a few minutes"
            )
        }
        self.assertEqual(self.assess(), "Error: Garmin rate limit")
        self.assertEqual(self.client.calls, [f"stats:{TODAY.isoformat()}"])

    def test_a_failed_source_is_listed(self):
        self.client.fail = {"lactate_threshold": RuntimeError("boom")}
        out = json.loads(self.assess())
        self.assertEqual(out["sources_failed"], ["lactate_threshold"])
        self.assertIsNone(out["lt_pace"])

    def test_blocked_dates_reach_the_engine_like_the_preview(self):
        # 1.1.1: the dates the athlete cannot run (asked by the intake) go into the projection, and the peak is
        # the largest planned week, the same numbers plan_preview gives for the same arguments
        trip = "2027-12-13,2027-12-14,2027-12-15,2027-12-16,2027-12-17,2027-12-18,2027-12-19"
        free = json.loads(self.assess())
        out = json.loads(self.assess(blocked_dates=trip))
        prev = json.loads(self.preview(blocked_dates=trip))
        self.assertEqual(out["projected_peak_km"], prev["summary"]["peak_km"])
        self.assertEqual(out["projected_long_km"], prev["summary"]["peak_long_km"])
        self.assertEqual(
            prev["summary"]["peak_km"], max(w["planned_km"] for w in prev["weeks"] if w["kind"] != "week0")
        )
        self.assertNotEqual(
            (out["projected_peak_km"], out["projected_long_km"]), (free["projected_peak_km"], free["projected_long_km"])
        )
        for bad in ("2027-02-30", "soon secret"):
            text = self.assess(blocked_dates=bad)
            self.assertTrue(text.startswith("Error: Invalid input: "), text)
            self.assertNotIn("secret", text)
        added = {}
        pt.register(
            lambda fn, name=None, description=None, **kw: added.__setitem__(name, (fn, description)),
            None,
            lambda: FakeClient(),
            store=ps.MemoryPlanStore(),
            today=lambda: TODAY,
        )
        self.assertIn("blocked_dates", added["plan_assess"][0].__code__.co_varnames)
        self.assertIn("blocked_dates", added["plan_assess"][1])


class Preview(Base):
    def test_preview_is_stored_once_per_content(self):
        out = json.loads(self.preview())
        self.assertEqual(out["kind"], "training_plan")
        stored = out["stored"]
        self.assertRegex(stored["plan_id"], r"^[0-9a-f]{32}$")
        self.assertEqual((stored["version"], stored["changed"]), (1, True))
        again = json.loads(self.preview(plan_id=stored["plan_id"]))
        self.assertEqual(again["stored"], {"plan_id": stored["plan_id"], "version": 1, "changed": False})
        self.assertEqual(again["content_hash"], out["content_hash"])
        row = self.store.get_plan(self.store.account_fp("123456"), stored["plan_id"])
        self.assertEqual(row["version_row"]["content_hash"], out["content_hash"])
        self.assertNotIn("window", row["version_row"]["body"])

    def test_answer_shape(self):
        out = json.loads(self.preview())
        sessions = [s for w in out["weeks"] for s in w["sessions"]]
        self.assertTrue(sessions)
        self.assertFalse(any("steps" in s for s in sessions))
        self.assertIn("dto_valid", out["invariants"]["checked"])
        self.assertIn("cross_engine", out["invariants"]["checked"])
        self.assertTrue(out["invariants"]["ok"], out["invariants"]["failed"])
        for item in out["window"]:
            day = dt.date.fromisoformat(item["date"])
            self.assertTrue(TODAY <= day <= TODAY + dt.timedelta(days=6))
            self.assertTrue(item["workout"].startswith("Coach "))
        self.assertTrue(out["window"])

    def test_fixed_calendar_sessions_but_not_our_own(self):
        out = json.loads(self.preview())
        hard = {s["date"] for w in out["weeks"] for s in w["sessions"] if s["hard_or_long"]}
        self.assertFalse({"2027-12-14", "2027-12-15", "2027-12-16"} & hard)
        # "Coach Long run" on 2027-12-18 is ours only by its workout id in the plan store; by name only while the
        # store cannot be read. A user's own workout named "Coach ..." is a fixed session.
        snap = run(pt.fetch_snapshot(self.client, TODAY, dt.date(2028, 2, 25), own_ids={8801}))[0]
        self.assertEqual([f.date.isoformat() for f in snap.fixed], ["2027-12-15"])
        self.assertTrue(snap.fixed[0].hard)
        snap = run(pt.fetch_snapshot(self.client, TODAY, dt.date(2028, 2, 25), own_ids=set()))[0]
        self.assertEqual([f.date.isoformat() for f in snap.fixed], ["2027-12-15", "2027-12-18"])
        snap = run(pt.fetch_snapshot(self.client, TODAY, dt.date(2028, 2, 25)))[0]
        self.assertEqual([f.date.isoformat() for f in snap.fixed], ["2027-12-15"])
        # plan_preview reads the ids from the store: no row owns 8801, so the long run on 12-19 is fixed.
        self.assertEqual(pt.own_workout_ids(lambda: self.store), set())
        self.assertIsNone(pt.own_workout_ids(lambda: BrokenStore()))
        moved = {s["date"] for w in out["weeks"] for s in w["sessions"] if s["role"] == "long"}
        self.assertNotIn("2027-12-18", moved)

    def test_overrides_and_refusals(self):
        base = json.loads(self.preview())
        key = next(s["key"] for w in base["weeks"] for s in w["sessions"] if s["role"] == "threshold")
        edits = json.dumps([{"kind": "easy", "key": key}, {"kind": "rest", "date": RACE}])
        out = json.loads(self.preview(overrides=edits))
        self.assertEqual(out["overrides"]["applied"], [{"kind": "easy", "key": key}])
        self.assertEqual(out["overrides"]["refused"][0]["rule"], "race_day")

    def _version_row(self, pid):
        return self.store.get_plan(self.store.account_fp("123456"), pid)

    def test_a_refused_override_makes_no_new_version(self):
        first = json.loads(self.preview())
        pid = first["stored"]["plan_id"]
        out = json.loads(self.preview(plan_id=pid, overrides=json.dumps([{"kind": "rest", "date": RACE}])))
        self.assertEqual(out["stored"], {"plan_id": pid, "version": 1, "changed": False})
        self.assertEqual(out["overrides"]["applied"], [])
        self.assertEqual([r["rule"] for r in out["overrides"]["refused"]], ["race_day"])
        self.assertIn("no new version", out["note"])
        row = self._version_row(pid)
        self.assertEqual(row["current_version"], 1)
        self.assertEqual(row["version_row"]["inputs"]["overrides"], [])

    def test_every_edit_refused_answers_dropped_and_keeps_the_stored_edits(self):
        # app test 7a: the refuse-all answer had no overrides.dropped; it is empty (the current version stays,
        # with its own edits) and the note says the stored edits stay
        first = json.loads(self.preview())
        pid = first["stored"]["plan_id"]
        out = json.loads(self.preview(plan_id=pid, overrides=json.dumps([{"kind": "rest", "date": RACE}])))
        self.assertEqual(out["overrides"]["dropped"], [])
        self.assertNotIn("stored edit", out["note"])
        long_s = next(s for w in first["weeks"] if w["kind"] == "taper" for s in w["sessions"] if s["role"] == "long")
        edit = {"kind": "cap_long", "date": long_s["date"], "km": 12.0}
        self.assertEqual(json.loads(self.preview(plan_id=pid, overrides=json.dumps([edit])))["stored"]["version"], 2)
        out = json.loads(self.preview(plan_id=pid, overrides=json.dumps([{"kind": "rest", "date": RACE}])))
        self.assertEqual(out["stored"], {"plan_id": pid, "version": 2, "changed": False})
        self.assertEqual(out["overrides"]["dropped"], [])
        self.assertIn("The current version's 1 stored edit (inputs.overrides of that version) stay", out["note"])
        self.assertTrue(out["note"].endswith("Training guidance, not medical advice."))
        self.assertEqual(self._version_row(pid)["version_row"]["inputs"]["overrides"], [edit])

    def test_every_edit_refused_still_applies_the_calls_other_inputs(self):
        # app test 6.3: with every override refused, a new B race given in the same call was dropped (the stored
        # version came back unchanged); the call's other inputs now make a new version, the edit is reported
        first = json.loads(self.preview())
        pid = first["stored"]["plan_id"]
        b_races = ARGS["b_races"] + ",2028-02-05:run"
        out = json.loads(
            self.preview(plan_id=pid, b_races=b_races, overrides=json.dumps([{"kind": "rest", "date": RACE}]))
        )
        self.assertEqual(out["stored"], {"plan_id": pid, "version": 2, "changed": True})
        self.assertEqual([r["rule"] for r in out["overrides"]["refused"]], ["race_day"])
        self.assertIn({"date": "2028-02-05", "kind": "run"}, out["inputs"]["b_races"])
        self.assertEqual(out["inputs"]["overrides"], [])
        self.assertEqual(self._version_row(pid)["version_row"]["inputs"]["b_races"], out["inputs"]["b_races"])

    def test_only_the_applied_overrides_are_stored(self):
        first = json.loads(self.preview())
        pid = first["stored"]["plan_id"]
        long_s = next(s for w in first["weeks"] if w["kind"] == "taper" for s in w["sessions"] if s["role"] == "long")
        edits = [{"kind": "cap_long", "date": long_s["date"], "km": 12.0}, {"kind": "rest", "date": RACE}]
        out = json.loads(self.preview(plan_id=pid, overrides=json.dumps(edits)))
        self.assertEqual(out["overrides"]["applied"], [edits[0]])
        self.assertEqual([r["rule"] for r in out["overrides"]["refused"]], ["race_day"])
        self.assertEqual(out["stored"], {"plan_id": pid, "version": 2, "changed": True})
        self.assertEqual(out["inputs"]["overrides"], [edits[0]])
        row = self._version_row(pid)
        self.assertEqual(row["version_row"]["inputs"]["overrides"], [edits[0]])
        self.assertEqual(row["version_row"]["body"]["overrides"]["refused"], [])
        self.assertEqual(row["version_row"]["content_hash"], out["content_hash"])
        # the same request again: nothing new to store
        again = json.loads(self.preview(plan_id=pid, overrides=json.dumps(edits)))
        self.assertEqual(again["stored"], {"plan_id": pid, "version": 2, "changed": False})

    def test_a_new_draft_never_stores_a_refused_edit(self):
        out = json.loads(self.preview(overrides=json.dumps([{"kind": "rest", "date": RACE}])))
        self.assertEqual([r["rule"] for r in out["overrides"]["refused"]], ["race_day"])
        self.assertEqual(out["inputs"]["overrides"], [])
        self.assertEqual(out["content_hash"], json.loads(self.preview())["content_hash"])
        row = self._version_row(out["stored"]["plan_id"])
        self.assertEqual(row["version_row"]["inputs"]["overrides"], [])

    def test_cap_long_override(self):
        base = json.loads(self.preview())
        long_s = next(s for w in base["weeks"] if w["kind"] == "taper" for s in w["sessions"] if s["role"] == "long")
        out = json.loads(self.preview(overrides=json.dumps([{"kind": "cap_long", "date": long_s["date"], "km": 12}])))
        self.assertEqual(out["overrides"]["refused"], [])
        self.assertEqual(next(s for w in out["weeks"] for s in w["sessions"] if s["key"] == long_s["key"])["km"], 12.0)
        for value in (
            '[{"kind": "cap_long", "km": 12}]',
            '[{"kind": "cap_long", "date": "2028-01-07"}]',
            '[{"kind": "cap_long", "date": "2028-01-07", "km": "12"}]',
            '[{"kind": "cap_long", "date": "soon", "km": 12}]',
        ):
            with self.subTest(value=value):
                self.assertTrue(self.preview(overrides=value).startswith("Error: Invalid input: "))

    def test_bad_overrides(self):
        for value in (
            "not json",
            "{}",
            '[{"kind": "grow"}]',
            '[{"kind": "easy", "key": "../x"}]',
            '[{"kind": "cap_week_km", "week_start": "2027-12-06", "km": -1}]',
            '[{"kind": "easy", "key": "20300220-run", "extra": 1}]',
            json.dumps([{"kind": "rest", "date": "2027-11-30"}] * 21),
        ):
            with self.subTest(value=value[:40]):
                self.assertTrue(self.preview(overrides=value).startswith("Error: Invalid input: "))

    def test_bad_plan_id(self):
        self.assertTrue(self.preview(plan_id="nope").startswith("Error: Invalid input: "))

    def test_foreign_plan_id_is_not_saved(self):
        out = json.loads(self.preview(plan_id="0" * 32))
        self.assertIsNone(out["stored"]["plan_id"])
        self.assertIn("no open plan", out["note"])

    def test_no_profile_id_means_not_saved(self):
        self.client.data[f"stats:{TODAY.isoformat()}"] = {}
        out = json.loads(self.preview())
        self.assertIsNone(out["stored"]["plan_id"])
        self.assertIn("account id", out["note"])

    def test_database_down_still_previews(self):
        for ready, word in ((True, "did not answer"), (False, "still starting"), (None, "did not answer")):
            with self.subTest(ready=ready):
                self.svc = pt.PlanService(lambda: self.client, lambda r=ready: BrokenStore(r), lambda: TODAY)
                with self.assertLogs("garmin_ext.plans", "WARNING"):
                    out = json.loads(self.preview())
                self.assertIsNone(out["stored"]["plan_id"])
                self.assertIn(word, out["note"])
                self.assertTrue(out["weeks"])


class PreviewWithWrites(Base):
    """PLAN_WRITES=on: the preview answers a commit token for the window's sessions."""

    def setUp(self):
        super().setUp()
        import plan_writes

        self.svc.commit_hook = plan_writes.commit_section

    def test_commit_token_and_ops(self):
        out = json.loads(self.preview(commit_days=7))
        commit = out["commit"]
        if not out["invariants"]["ok"]:
            self.assertIsNone(commit["token"])
            return
        self.assertTrue(commit["token"].startswith("ct1."))
        self.assertEqual(commit["days"], 7)
        self.assertEqual({o["op"] for o in commit["ops"]}, {"create"})
        self.assertEqual(sorted(o["date"] for o in commit["ops"]), [w["date"] for w in out["window"]])
        self.assertTrue(all(TODAY.isoformat() <= o["date"] <= "2027-11-30" for o in commit["ops"]))
        self.assertNotIn("dto", json.dumps(commit))

    def test_rules_v2_output_gets_a_token_and_course_id_binds_it(self):
        out = json.loads(self.preview(commit_days=7, course_id="4242"))
        self.assertTrue(out["invariants"]["ok"], out["invariants"]["failed"])
        self.assertTrue(out["acwr"]["enforced"])
        self.assertTrue(out["race_pacing"]["segments"])
        self.assertTrue(out["commit"]["token"].startswith("ct1."))
        pid = out["stored"]["plan_id"]
        # the course is an input: no course is another version with its own token
        other = json.loads(self.preview(commit_days=7, plan_id=pid))
        self.assertNotEqual(other["content_hash"], out["content_hash"])
        self.assertEqual((other["stored"]["version"], other["stored"]["changed"]), (2, True))
        self.assertTrue(other["commit"]["token"].startswith("ct1."))
        self.assertNotEqual(other["commit"]["token"], out["commit"]["token"])
        self.assertNotIn("course_id", other["inputs"])
        self.assertEqual(out["inputs"]["course_id"], 4242)

    def test_writes_on_tool_takes_course_id(self):
        added = {}
        pt.register(
            lambda fn, name=None, description=None, **kw: added.setdefault(name, fn),
            None,
            lambda: self.client,
            writes=True,
            store=self.store,
            today=lambda: TODAY,
        )
        out = json.loads(run(added["plan_preview"](**ARGS, course_id="4242")))
        self.assertEqual(out["race_pacing"]["course_id"], 4242)
        self.assertIn("commit", out)

    def test_bad_commit_days_and_no_token_without_a_store(self):
        self.assertTrue(self.preview(commit_days=40).startswith("Error: Invalid input: commit_days"))
        svc = pt.PlanService(lambda: self.client, lambda: BrokenStore(), lambda: TODAY)
        svc.commit_hook = lambda *a: 1 / 0
        with self.assertLogs("garmin_ext.plans", "WARNING"):
            out = json.loads(run(svc.preview(**ARGS)))
        self.assertIsNone(out["commit"]["token"])

    def test_without_writes_no_commit_object(self):
        self.svc.commit_hook = None
        self.assertNotIn("commit", json.loads(self.preview()))


class Get(Base):
    def test_get_returns_the_stored_preview_without_garmin(self):
        stored = json.loads(self.preview())["stored"]
        self.client.calls.clear()
        out = json.loads(self.svc.get(""))
        self.assertEqual(out["stored"]["plan_id"], stored["plan_id"])
        self.assertEqual(out["stored"]["status"], "draft")
        self.assertRegex(out["stored"]["built_on"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertIn("stored preview", out["note"])
        self.assertEqual(self.client.calls, [])
        self.assertEqual(json.loads(self.svc.get(stored["plan_id"]))["stored"]["version"], 1)

    def test_a_draft_is_shown_and_says_it_is_not_tracked(self):
        stored = json.loads(self.preview())["stored"]
        out = json.loads(self.svc.get(""))  # plan_get still gives the latest draft
        self.assertEqual((out["stored"]["plan_id"], out["stored"]["status"]), (stored["plan_id"], "draft"))
        self.assertIn(pt.NOTE_DRAFT, out["note"])
        self.store.move_plan(stored["plan_id"], "active")
        self.assertNotIn(pt.NOTE_DRAFT, json.loads(self.svc.get(""))["note"])

    def test_empty_and_unknown(self):
        self.assertEqual(self.svc.get(""), pt.TEXT_NO_PLAN)
        self.assertEqual(self.svc.get("a" * 32), pt.TEXT_NOT_FOUND)
        self.assertTrue(self.svc.get("../etc").startswith("Error: Invalid input: "))

    def test_database_texts(self):
        for ready, text in ((True, pt.TEXT_DB), (False, pt.TEXT_STARTING), (None, pt.TEXT_DB)):
            with self.subTest(ready=ready):
                svc = pt.PlanService(lambda: self.client, lambda r=ready: BrokenStore(r), lambda: TODAY)
                with self.assertLogs("garmin_ext.plans", "WARNING") as logs:
                    self.assertEqual(svc.get(""), text)
                self.assertEqual(logs.output, ["WARNING:garmin_ext.plans:plans: plan_get failed (StoreError)"])

    def test_only_the_history_accounts_plans(self):
        stored = json.loads(self.preview())["stored"]
        self.store.meta[ps.META_ACCOUNT] = self.store.account_fp("999999")  # another Garmin account
        self.assertEqual(self.svc.get(""), pt.TEXT_NO_PLAN)
        self.assertEqual(self.svc.get(stored["plan_id"]), pt.TEXT_NOT_FOUND)
        self.store.meta[ps.META_ACCOUNT] = self.store.account_fp("123456")
        self.store.meta[ps.META_MISMATCH] = "yes"
        self.assertEqual(self.svc.get(""), pt.TEXT_NO_ACCOUNT)
        del self.store.meta[ps.META_MISMATCH]
        self.assertEqual(json.loads(self.svc.get(""))["stored"]["plan_id"], stored["plan_id"])
        for value in (None, "", "not-a-fingerprint"):
            with self.subTest(value=value):
                if value is None:
                    del self.store.meta[ps.META_ACCOUNT]
                else:
                    self.store.meta[ps.META_ACCOUNT] = value
                self.assertEqual(self.svc.get(""), pt.TEXT_NO_ACCOUNT)
                self.assertEqual(self.svc.get(stored["plan_id"]), pt.TEXT_NO_ACCOUNT)
        self.assertTrue(pt.TEXT_NO_ACCOUNT.startswith("No data: "))

    def test_older_rules_are_flagged(self):
        stored = json.loads(self.preview())["stored"]
        self.assertNotIn("server_rules_version", json.loads(self.svc.get(""))["stored"])
        self.store.versions[(stored["plan_id"], 1)]["rules_version"] = 2
        out = json.loads(self.svc.get(""))
        self.assertTrue(out["stored"]["rules_changed"])
        # app test 0.2: the server's rules version is shown beside the stored one
        self.assertEqual((out["stored"]["rules_version"], out["stored"]["server_rules_version"]), (2, pe.RULES_VERSION))
        self.assertIn(f"version 2; the server's rules are now version {pe.RULES_VERSION}", out["note"])

    def test_without_a_plan_id_the_active_plan_else_the_latest_draft(self):
        # app test: plan_get() answered the latest draft, which is the documented rule while no plan is active
        older = json.loads(self.preview())["stored"]["plan_id"]
        newer = json.loads(self.preview(goal_time="3:58:00"))["stored"]["plan_id"]
        self.assertNotEqual(older, newer)
        self.assertEqual(json.loads(self.svc.get(""))["stored"]["plan_id"], newer)
        self.store.move_plan(older, "active", TODAY)
        self.assertEqual(json.loads(self.svc.get(""))["stored"]["plan_id"], older)


class Registration(unittest.TestCase):
    def setUp(self):
        self.added = {}

        def adder(fn, name=None, description=None, **kwargs):
            self.added[name] = (fn, description)
            return fn

        self.adder = adder

    def test_three_read_tools_and_the_write_tools_only_with_writes(self):
        pt.register(self.adder, None, lambda: FakeClient(), store=ps.MemoryPlanStore(), today=lambda: TODAY)
        self.assertEqual(sorted(self.added), sorted(pt.TOOL_NAMES))
        self.assertNotIn("commit_days", self.added["plan_preview"][0].__code__.co_varnames)
        self.assertNotIn("plan_commit", self.added["plan_preview"][1])
        self.added.clear()
        pt.register(
            self.adder, None, lambda: FakeClient(), writes=True, store=ps.MemoryPlanStore(), today=lambda: TODAY
        )
        self.assertEqual(sorted(self.added), sorted(pt.TOOL_NAMES + ("plan_cancel", "plan_commit")))
        self.assertIn("commit_days", self.added["plan_preview"][0].__code__.co_varnames)
        self.assertIn("plan_commit", self.added["plan_preview"][1])

    SIGNATURES = {  # SHA-256 of str(inspect.signature(fn)): the input schema the SDK builds from it
        (False, "plan_assess"): "c7375cedf1502f290a787d17e720e595d61df1a4824595f41ad1d53ad507e79b",
        (False, "plan_preview"): "f58b96f29315b2cc6bc48810c5f23cfdcb9bf6daa3b2a535d1b4fb2f42964546",
        (True, "plan_assess"): "c7375cedf1502f290a787d17e720e595d61df1a4824595f41ad1d53ad507e79b",
        (True, "plan_preview"): "aa79eb123a54b716f0b9519d147bca41f86b20057db87286399906c8eaf90d3e",
    }

    def test_signatures_and_every_argument_passed_on(self):
        """1.4.1 review R10: the tool functions' signatures stay as they were (tools/list is built from them), and
        each passes every argument it takes on to the service, under its own name."""
        import hashlib
        import inspect
        from unittest import mock

        for writes in (False, True):
            self.added.clear()
            pt.register(
                self.adder, None, lambda: FakeClient(), writes=writes, store=ps.MemoryPlanStore(), today=lambda: TODAY
            )
            for name, method in (("plan_assess", "assess"), ("plan_preview", "preview")):
                with self.subTest(writes=writes, tool=name):
                    fn = self.added[name][0]
                    sig = inspect.signature(fn)
                    self.assertEqual(hashlib.sha256(str(sig).encode()).hexdigest(), self.SIGNATURES[(writes, name)])
                    given = {p: f"value-{i}" for i, p in enumerate(sig.parameters)}
                    with mock.patch.object(pt.PlanService, method, mock.AsyncMock(return_value="ok")) as called:
                        self.assertEqual(asyncio.run(fn(**given)), "ok")
                    self.assertEqual(called.call_args.args, ())
                    self.assertEqual(called.call_args.kwargs, given)

    def test_descriptions_carry_the_roles(self):
        pt.register(self.adder, None, lambda: FakeClient(), store=ps.MemoryPlanStore(), today=lambda: TODAY)
        self.assertIn("intake interviewer", self.added["plan_assess"][1])
        self.assertIn("coach critic", self.added["plan_preview"][1])
        self.assertIn("never Garmin", self.added["plan_get"][1])
        for _fn, text in self.added.values():
            self.assertTrue(text.isascii())
        # review finding e: a short goal's example, hours first
        for tool in ("plan_assess", "plan_preview"):
            self.assertIn("0:21:30 for a 5K", self.added[tool][1])
        self.assertEqual(pt.parse_goal("0:21:30"), 1290)

    def test_registered_functions_run(self):
        store = ps.MemoryPlanStore()
        store.meta[ps.META_ACCOUNT] = store.account_fp("123456")
        client = FakeClient()
        pt.register(self.adder, None, lambda: client, store=store, today=lambda: TODAY)
        out = json.loads(run(self.added["plan_preview"][0](**ARGS)))
        self.assertTrue(out["stored"]["changed"])
        self.assertIn("plan_assessment", run(self.added["plan_assess"][0](race_date=RACE)))
        got = json.loads(run(self.added["plan_get"][0]()))
        self.assertEqual(got["stored"]["plan_id"], out["stored"]["plan_id"])

    def test_store_from_config_is_built_once(self):
        class Cfg:
            database_url = "postgresql://u:p@h/db"

        made = []
        orig = ps.PgPlanStore
        pt._STORE.clear()
        try:
            ps.PgPlanStore = lambda dsn: made.append(dsn) or object()
            first = pt.store_from_config(Cfg())
            self.assertIs(pt.store_from_config(Cfg()), first)
            self.assertEqual(len(made), 1)
        finally:
            ps.PgPlanStore = orig
            pt._STORE.clear()


class Parsing(unittest.TestCase):
    def test_days_and_defaults(self):
        i = pt.plan_inputs(TODAY, RACE, run_days="tue,thu,sat,sun")
        self.assertEqual(i.run_days, (1, 3, 5, 6))
        self.assertEqual(i.rest_days, (0, 2, 4))
        j = pt.plan_inputs(TODAY, RACE, rest_days="mon")
        self.assertEqual(j.run_days, (1, 2, 3, 4, 5, 6))
        self.assertEqual(pt.plan_inputs(TODAY, RACE).rest_days, pe.PlanInputs(race_date=TODAY).rest_days)

    def test_a_weekday_is_a_real_name_or_abbreviation(self):
        """Only the three letters, the full name or a usual abbreviation, in any case (review Q17: the first
        three letters alone made "sunny" Sunday and "monthly" Monday)."""
        names = (
            ("mon", "Monday"),
            ("TUE", "tues", "Tuesday"),
            ("wed", "Weds", "WEDNESDAY"),
            ("thu", "thur", "Thurs", "thursday"),
            ("Fri", "friday"),
            ("sat", " Saturday "),
            ("sun", "Sunday"),
        )
        for day, forms in enumerate(names):
            for form in forms:
                self.assertEqual(pt.parse_weekday(form, "long_run_day"), day, form)
        for bad in (
            "sunny",
            "monthly",
            "saturn",
            "friend",
            "wedding",
            "thunder",
            "tuesdays",
            "su",
            "s",
            "",
            None,
            "mon.",
            "mon tue",
            "0",
            6,
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(pt.BadInput) as raised:
                    pt.parse_weekday(bad, "long_run_day")
                self.assertEqual(
                    str(raised.exception), "long_run_day must be a weekday name: mon, tue, wed, thu, fri, sat or sun"
                )
        self.assertEqual(pt.parse_days("Sunday, mon; Thurs", "run_days"), (0, 3, 6))
        with self.assertRaises(pt.BadInput):
            pt.parse_days("mon, sunny", "run_days")

    def test_rest_days_not_given_are_in_no_sports_day_list(self):
        # 1.2.0 live test A2: run Tue/Thu/Sat/Sun and swim Mon/Wed/Fri with no rest_days failed with "no swim day
        # is left once the rest days are taken out" (every non-run day was made a rest day, the swim days too)
        i = pt.plan_inputs(
            TODAY,
            "2028-03-05",
            race_distance="10k",
            plan_sports="run,swim",
            run_days="tue,thu,sat,sun",
            swim_days="mon,wed,fri",
        )
        self.assertEqual(i.rest_days, ())
        self.assertEqual(i.swim_days, (0, 2, 4))
        # swim_days not given: the swims' default days (tue, thu, sat, sun) are no rest day either
        j = pt.plan_inputs(TODAY, "2028-03-05", race_distance="10k", plan_sports="run,swim", run_days="mon,wed,sat")
        self.assertEqual(j.rest_days, (4,))
        # rest days the athlete gave still win, and the error names the arguments
        with self.assertRaises(pt.BadInput) as cm:
            pt.plan_inputs(
                TODAY,
                "2028-03-05",
                race_distance="10k",
                plan_sports="run,swim",
                run_days="tue,thu,sat,sun",
                swim_days="mon,wed,fri",
                rest_days="mon,wed,fri",
            )
        self.assertEqual(
            str(cm.exception),
            "no swim day is left once the rest days are taken out: every day of "
            "swim_days (mon, wed, fri) is in rest_days (mon, wed, fri); give other "
            "swim_days or rest_days",
        )
        with self.assertRaises(pt.BadInput) as cm:
            pt.plan_inputs(
                TODAY, "2028-03-05", race_distance="10k", plan_sports="run,swim", rest_days="tue,thu,sat,sun"
            )
        self.assertIn("swim_days (not given, so tue, thu, sat, sun) is in rest_days", str(cm.exception))
        with self.assertRaises(pt.BadInput) as cm:
            pt.plan_inputs(TODAY, "2028-03-05", race_distance="10k", run_days="mon,tue", rest_days="mon,tue")
        self.assertIn("every day of run_days (mon, tue) is in rest_days (mon, tue)", str(cm.exception))

    def test_goal_b_races_blocked(self):
        i = pt.plan_inputs(
            TODAY,
            RACE,
            goal_time="3:29:59",
            b_races="2028-01-28:tri_full; 2028-01-09",
            blocked_dates="2027-12-23,2027-12-23,2027-12-30",
        )
        self.assertEqual(i.goal_time_s, 3 * 3600 + 29 * 60 + 59)
        self.assertEqual(
            [(b.date.isoformat(), b.kind) for b in i.b_races], [("2028-01-09", "tri_half"), ("2028-01-28", "tri_full")]
        )
        self.assertEqual(len(i.blocked_dates), 2)

    def test_race_distances_and_distance_km(self):
        # plan rules v4: 5k, 10k and a custom distance (3 to 42.195 km) besides the half and the marathon
        for name in ("5k", "10k", "half", "marathon", "HALF "):
            with self.subTest(race_distance=name):
                i = pt.plan_inputs(TODAY, RACE, race_distance=name)
                self.assertEqual(i.race_distance, name.strip().lower())
                self.assertIsNone(i.distance_m)
        custom = pt.plan_inputs(TODAY, RACE, race_distance="custom", distance_km="15")
        self.assertEqual((custom.distance_m, custom.rules_distance), (15000.0, "10k"))
        self.assertEqual(
            pt.plan_inputs(TODAY, RACE, race_distance="custom", distance_km=42.195).rules_distance, "marathon"
        )
        self.assertEqual(pt.plan_inputs(TODAY, RACE, race_distance="5k", max_long_km=6).max_long_km, 6.0)
        bad = [
            (dict(race_distance="50k"), "race_distance must be 5k, 10k, half, marathon or custom"),
            (dict(race_distance="custom"), "race_distance custom needs distance_km, a number of km from 3 to 42.195"),
            (
                dict(race_distance="custom", distance_km="nan"),
                "race_distance custom needs distance_km, a number of km from 3 to 42.195",
            ),
            (dict(race_distance="custom", distance_km="50"), pe.TEXT_ULTRA),
            (dict(race_distance="custom", distance_km="2.5"), "distance_km must be from 3 to 42.195"),
            (dict(race_distance="10k", distance_km="10"), "distance_km is only for race_distance custom"),
            (dict(race_distance="5k", max_long_km=5), "max_long_km must be from 6 to 32"),
            (dict(race_distance="half", max_long_km=8), "max_long_km must be from 10 to 32"),
            (dict(race_distance="5k", goal_time="2:00:00"), "goal_time must be from 0:10:00 to 1:30:00"),
        ]
        for kw, text in bad:
            with self.subTest(**kw), self.assertRaises(pt.BadInput) as cm:
                pt.plan_inputs(TODAY, RACE, **kw)
            self.assertEqual(str(cm.exception), text)

    def test_snapshot_parsers(self):
        self.assertEqual(pt.predictions([{"timeMarathon": 99}, {"timeMarathon": 12000}]), (("marathon", 12000),))
        self.assertEqual(pt.predictions("x"), ())
        self.assertIsNone(pt.vo2max([{"generic": {"vo2MaxValue": 400}}]))
        self.assertEqual(pt.vo2max({"generic": {"vo2MaxValue": 50}}), 50)
        weeks, runs, longest = pt.run_history(
            [{"activityType": {"typeKey": "running"}, "distance": 5000, "startTimeLocal": "bad"}, "junk"], TODAY
        )
        self.assertEqual((sum(weeks), sum(runs), longest), (0, 0, None))

    def test_snapshot_failure_of_schedule(self):
        client = FakeClient()
        client.data["schedule"] = {"errors": ["x"]}
        snap, pid, failed = run(pt.fetch_snapshot(client, TODAY, dt.date(2028, 2, 25)))
        self.assertEqual(failed, ["schedule"])
        self.assertEqual(pid, "123456")
        self.assertEqual(snap.fixed, ())
        self.assertIsInstance(sc.compact_json({"x": 1}), str)


class FinalDays(unittest.TestCase):
    """check_final_days on a rebuilt version: one run a day (-run or -brick), at most two sessions, no key twice.
    Review 1.2.0 TW-1: it counted every session of a day as a run, so every rebuilt multisport plan failed."""

    @staticmethod
    def answer(*sessions):
        return {
            "invariants": {"ok": True, "failed": []},
            "weeks": [
                {
                    "week": 1,
                    "sessions": [dict(key=k, date=f"{k[:4]}-{k[4:6]}-{k[6:8]}", **extra) for k, extra in sessions],
                }
            ],
        }

    def failed(self, answer):
        pt.check_final_days(answer)
        return {i["id"]: i["detail"] for i in answer["invariants"]["failed"]}

    def test_legal_multisport_days_pass(self):
        a = self.answer(
            ("20271130-run", {}),
            ("20271130-swim", {"sport": "swim"}),
            ("20271201-bike", {"sport": "bike"}),
            ("20271201-swim", {"sport": "swim"}),
            ("20271204-bike", {"sport": "bike"}),
            ("20271204-brick", {"sport": "run"}),
            ("20271205-run", {}),
        )
        self.assertEqual(self.failed(a), {})
        self.assertTrue(a["invariants"]["ok"])

    def test_two_runs_three_sessions_or_a_key_twice_fail(self):
        cases = [
            ((("20271130-run", {}), ("20271130-brick", {"sport": "run"})), "2027-11-30: 2 runs"),
            ((("20271130-run", {}), ("20271130-race", {})), "2027-11-30: 2 runs"),
            (
                (("20271130-run", {}), ("20271130-bike", {"sport": "bike"}), ("20271130-swim", {"sport": "swim"})),
                "2027-11-30: 3 sessions",
            ),
            (
                (("20271130-swim", {"sport": "swim"}), ("20271130-swim", {"sport": "swim"})),
                "key 20271130-swim: 2 sessions",
            ),
        ]
        for sessions, detail in cases:
            with self.subTest(detail=detail):
                a = self.answer(*sessions)
                self.assertIn(detail, self.failed(a).get("one_run_per_day", ""))
                self.assertFalse(a["invariants"]["ok"])

    def test_a_b_race_counts_as_a_run_only_for_a_run_or_a_triathlon(self):
        # Re-review 1.2.0 RR-RUN-4/MS-2/TOOLS-1: a B race session is stored with no "sport" (its kind in
        # "structure"), and a swim B race day that also holds the easy run counted as 2 runs
        for kind in pe.B_RACE_KINDS:
            with self.subTest(kind=kind):
                a = self.answer(
                    ("20270206-b", {"role": "b_race", "structure": kind}), ("20270206-run", {"role": "easy"})
                )
                runs = "2027-02-06: 2 runs" in self.failed(a).get("one_run_per_day", "")
                self.assertEqual(runs, kind == "run" or kind.startswith("tri_"))
        a = self.answer(
            ("20270206-b", {"role": "b_race", "structure": "bike"}),
            ("20270206-swim", {"sport": "swim", "role": "easy"}),
        )
        self.assertEqual(self.failed(a), {})

    def test_a_rebuilt_plan_with_a_swim_b_race_keeps_its_token(self):
        # the repro: a half with swims and a swim B race on a run day, rebuilt a week later
        inputs = pe.PlanInputs(
            race_date=dt.date(2027, 4, 18),
            race_distance="half",
            run_days=(1, 2, 3, 5, 6),
            rest_days=(0, 4),
            long_run_day=6,
            b_races=(pe.BRace(dt.date(2027, 2, 6), "swim"),),
            plan_sports=("run", "swim"),
        )
        today = dt.date(2026, 11, 25)
        snap = pe.Snapshot(
            today=today,
            week_m=(pe.Meters(40000.0),) * 8,
            week_runs=(5,) * 8,
            longest_run_8w_m=pe.Meters(14000.0),
            lt_speed_mps=pe.MetersPerSecond(3.4),
            prediction_s=(("half", 6300),),
        )
        plan = pt.build_rebuilt(inputs, snap, None)
        prior = pe.plan_answer(plan)
        prior["basis"] = pe.plan_basis(plan)
        day = sorted(s["key"] for w in prior["weeks"] for s in w["sessions"] if s["date"] == "2027-02-06")
        self.assertEqual(day, ["20270206-b", "20270206-run"])
        again = pe.plan_answer(pt.build_rebuilt(inputs, dataclasses.replace(snap, today=dt.date(2026, 12, 2)), prior))
        pt.check_final_days(again)
        self.assertTrue(again["invariants"]["ok"], again["invariants"])

    def test_a_rebuilt_triathlon_plan_keeps_its_token(self):
        import plan_multi as pm  # the repro of TW-1: a stored 70.3 plan rebuilt the next day

        today = dt.date(2026, 11, 25)
        inputs = pe.PlanInputs(race_date=dt.date(2027, 6, 6), sport="tri", race_distance="70.3", tri_preset="70.3")
        plan = pt.build_rebuilt(inputs, pm.sample_snapshot(today, [30] * 8, [5] * 8, [4000] * 8), None)
        prior = pe.plan_answer(plan)
        prior["basis"] = pe.plan_basis(plan)
        later = today + dt.timedelta(days=1)
        again = pe.plan_answer(
            pt.build_rebuilt(inputs, pm.sample_snapshot(later, [30] * 8, [5] * 8, [4000] * 8), prior)
        )
        self.assertTrue(again["invariants"]["ok"], again["invariants"])
        pt.check_final_days(again)
        self.assertTrue(again["invariants"]["ok"], again["invariants"])


class LoadsAndPacing(Base):
    """Rules v2: the planned all-sport ACWR's inputs and the race pacing's course read."""

    def test_activity_loads_and_garmin_loads_reach_the_plan(self):
        out = json.loads(self.preview())
        acwr = out["acwr"]
        self.assertTrue(acwr["enforced"], acwr["reason"])
        self.assertEqual(acwr["load_per_min"]["run"], 1.6)
        self.assertEqual(acwr["load_per_min"]["bike"], 1.0)
        self.assertEqual(len(acwr["checks"]), 3)
        self.assertEqual(out["sources_failed"], [])
        self.assertNotIn("race_pacing", out)
        self.assertFalse([c for c in self.client.calls if c.startswith("course:")])
        self.assertEqual(sum(c.startswith("training_status:") for c in self.client.calls), 3)

    def test_assess_reports_garmins_ratio_today(self):
        out = json.loads(self.assess())
        self.assertEqual(out["acwr"], 0.69)

    def test_failed_training_status_means_not_enforced(self):
        self.client.fail = {
            f"training_status:{TODAY.isoformat()}": RuntimeError("boom"),
            f"training_status:{(TODAY - dt.timedelta(days=14)).isoformat()}": RuntimeError("boom"),
        }
        with self.assertLogs("garmin_ext.status", "WARNING"):
            out = json.loads(self.preview())
        self.assertFalse(out["acwr"]["enforced"])
        self.assertEqual(out["sources_failed"], ["training_status", "training_status_14d"])
        self.assertIn("acwr_not_enforced", [w["id"] for w in out["warnings"]])

    def test_course_id_adds_race_pacing_from_one_course_read(self):
        out = json.loads(self.preview(course_id="4242"))
        rp = out["race_pacing"]
        self.assertEqual(rp["course_id"], 4242)
        self.assertEqual([s["kind"] for s in rp["segments"]], ["flat", "climb", "flat"])
        self.assertEqual(rp["segments"][1]["grade_pct"], 3.0)
        self.assertEqual(self.client.calls.count("course:4242"), 1)
        self.assertNotIn("SECRET", json.dumps(out))
        stored = json.loads(self.svc.get(out["stored"]["plan_id"]))
        self.assertEqual(stored["race_pacing"], rp)
        self.assertEqual(stored["inputs"]["course_id"], 4242)

    def test_unknown_course_is_listed_as_failed(self):
        out = json.loads(self.preview(course_id="99"))
        self.assertEqual(out["race_pacing"]["missing"], ["course"])
        self.assertEqual(out["sources_failed"], ["course"])
        self.client.data["course:98"] = {"geoPoints": [{"distance": 0, "elevation": None}]}
        self.assertEqual(json.loads(self.preview(course_id="98"))["race_pacing"]["missing"], ["course"])

    def test_bad_course_id_never_reaches_garmin(self):
        for value in ("../x", "-1", "12a", "0012", "1" * 16, True):
            with self.subTest(value=value):
                out = self.preview(course_id=value)
                self.assertTrue(out.startswith("Error: Invalid input: "), out)
                self.assertNotIn("../x", out)
        self.assertEqual(self.client.calls, [])
        self.assertIsNone(pt.parse_course_id(""))
        self.assertIsNone(pt.parse_course_id(0))
        self.assertEqual(pt.parse_course_id(17), 17)

    def test_parsers(self):
        acts = pt.activity_loads(
            [
                "junk",
                {"startTimeLocal": "2027-11-19 07:00:00", "duration": 0, "activityTrainingLoad": 5},
                {"startTimeLocal": "2027-11-19 07:00:00", "duration": 600, "activityTrainingLoad": None},
                {"startTimeLocal": "2020-01-01 07:00:00", "duration": 600, "activityTrainingLoad": 5},
                {
                    "activityType": {"typeKey": "lap_swimming"},
                    "startTimeLocal": "2027-11-19 07:00:00",
                    "duration": 1800,
                    "activityTrainingLoad": 30,
                    "distance": 2000,
                },
            ],
            TODAY,
        )
        self.assertEqual([(a.sport, a.load, a.meters) for a in acts], [("swim", 30.0, 2000.0)])
        self.assertEqual(pt.garmin_loads({"training_status": _status(100, 0)}, TODAY), ())
        self.assertEqual(
            pt.garmin_loads({"training_status": _status(100, 90)}, TODAY), (pe.GarminLoad(TODAY, 100.0, 90.0),)
        )
        self.assertIsNone(pt.course_of("x"))
        self.assertIsNone(pt.course_of({"geoPoints": [{"distance": 0, "elevation": 3}]}))
        course = pt.course_of(_course_payload())
        self.assertEqual(course.distance_m, 42200.0)
        self.assertEqual(len(course.climbs), 1)
        fixed = pt.fixed_sessions(
            [
                {
                    "scheduleDate": "2027-12-15",
                    "workoutName": "Ride",
                    "workoutType": "cycling",
                    "estimatedDurationInSecs": 7200,
                }
            ],
            {},
        )
        self.assertEqual(fixed[0].minutes, 120.0)


class DescriptionsNameTheCalendarRules(unittest.TestCase):
    """Verifier of final7 (V2-F9): the preview's description said nothing of D-cal (the calendar's workouts count
    toward volume, the long session and quality) or D-hard (at most 2 hard or long days in a row)."""

    def test_the_preview_description_says_both(self):
        for said in (
            "at most 2 days in a row hold a hard or long session",
            "calendar_volume",
            "calendar_long",
            "calendar_quality",
            "never cuts them",
        ):
            self.assertIn(said, pt.PREVIEW_DESCRIPTION)


class DescriptionNamesEveryEdit(unittest.TestCase):
    """1.4.1 (review D44): the preview's description names every override kind the engine takes, with its fields,
    since a wrong shape is refused with a text that points back to the description."""

    def test_every_override_kind_is_in_the_kind_list(self):
        kinds = pt.PREVIEW_DESCRIPTION.split('{"kind": ', 1)[1].split(",", 1)[0].split("|")
        self.assertEqual(sorted(kinds), sorted(pe.OVERRIDE_KINDS))
        for fields in ("easy {key or date}", "cap_km {key or date, km}", "cap_long {date or key, km}"):
            self.assertIn(fields, pt.PREVIEW_DESCRIPTION)
        self.assertIn("shorten one run (cap_km)", pt.PREVIEW_DESCRIPTION)

    def test_scope_and_consent_come_in_the_first_paragraph(self):
        # 1.4.1 (review D10): both texts run past 6,000 characters; a client that keeps only the start (2,048)
        # still has the scope and, for the preview, the consent rule.
        for text in (pt.ASSESS_DESCRIPTION, pt.PREVIEW_DESCRIPTION):
            first = text.split("\n\n", 1)[0]
            self.assertIn(pt.TRAINING_ONLY, first)
            self.assertLess(len(first), 2048)
            self.assertEqual(text.count(pt.TRAINING_ONLY), 1)
        self.assertIn("only with their approval in this conversation", pt.PREVIEW_DESCRIPTION.split("\n\n", 1)[0])

    def test_every_consent_sentence_of_the_served_preview_comes_early(self):
        # 1.4.5: the notes on accept_changes and on plan_commit's token stood after 5,000 characters of arguments.
        import plan_writes

        for notes in ((pt.ACCEPT_NOTE,), (plan_writes.PREVIEW_COMMIT_NOTE, pt.ACCEPT_NOTE)):
            served = pt._consent_first(pt.PREVIEW_DESCRIPTION, *notes)
            for note in notes:
                self.assertLess(served.index(note) + len(note), 3000)
            self.assertEqual(sorted(served), sorted("\n\n".join((pt.PREVIEW_DESCRIPTION, *notes))), "nothing lost")
            self.assertTrue(served.startswith(pt.PREVIEW_DESCRIPTION.split("\n\n", 1)[0]))

    def test_the_write_and_review_texts_say_what_the_code_does(self):
        # 1.4.1 (review D11): plan_commit writes rides, swims and bricks too and skips a day with another workout
        # of the same sport; rule A8 also fires on a rest or no-hard cap (review rules v2); a fitness plan has no
        # race_date.
        import plan_review_tools
        import plan_writes

        self.assertIn("schedules the sessions listed", plan_writes.COMMIT_DESCRIPTION)
        self.assertIn("another workout of the same sport", plan_writes.COMMIT_DESCRIPTION)
        self.assertIn(
            "today's only for an A8 change: a red day, or a rest or no-hard cap", plan_writes.APPLY_DESCRIPTION
        )
        self.assertIn("a missed week and a red or capped day", plan_review_tools.DESCRIPTION)
        self.assertIn("race_date YYYY-MM-DD (required for a race)", pt.PREVIEW_DESCRIPTION)


if __name__ == "__main__":
    unittest.main()
