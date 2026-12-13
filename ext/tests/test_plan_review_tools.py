"""plan_review_week, plan_preview(accept_changes) and plan_apply_changes end to end, on one fake Garmin (the
reads of test_plan_tools, the writes of test_plan_writes) and MemoryPlanStore. Standard library only. Every
test joins the write helper's threads in its cleanup (ci-unittest fails on leaked threads)."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import unittest
import unittest.mock

import garmin_paths
import plan_activate as pa
import plan_engine as pe
import plan_review as pr
import plan_review_tools as prt
import plan_store as ps
import plan_tools as pt
import plan_writes as pw
import test_plan_tools as tpt
import test_plan_writes as tpw
import tool_errors

BUILT = tpt.TODAY  # 2027-11-24, a Wednesday: the plan is built and committed
REVIEW = dt.date(2027, 12, 6)  # the Monday after week 1 (2027-11-29): nothing was run in it
WEEK = dt.date(2027, 11, 29)
T0 = dt.datetime(2027, 11, 24, 7, 0, tzinfo=dt.timezone.utc)


class Garmin(tpw.FakeGarmin):
    """Writes and the calendar as test_plan_writes' fake, every other read as test_plan_tools' fake."""

    def __init__(self):
        super().__init__()
        self.reads = tpt.FakeClient()
        # no marathon or half prediction: these flows were written for the easy band on LT multiples (from the
        # marathon prediction the first weeks place less and the reviews propose other changes)
        self.reads.data["race_predictions"] = {"time5K": 1200}
        self.profile = 123456

    garmin_connect_activities = tpt.ACTIVITIES_PATH

    def get_stats(self, day):
        self._read("stats")
        return {"userProfileId": self.profile}

    def connectapi(self, path, params=None):
        return self.reads.connectapi(path, params)

    def get_training_status(self, d):
        return self.reads.get_training_status(d)

    def get_lactate_threshold(self):
        return self.reads.get_lactate_threshold()

    def get_race_predictions(self):
        return self.reads.get_race_predictions()

    def get_max_metrics(self, d):
        return self.reads.get_max_metrics(d)

    def get_cycling_ftp(self):
        return self.reads.get_cycling_ftp()

    def get_hrv_data(self, d):
        return {}

    def get_sleep_data(self, d):
        return {}


def run(coro):
    return asyncio.run(coro)


class Flow(unittest.TestCase):
    COMMIT_DAYS = 14
    # extra preview arguments per test: week 2 capped under week 1, so pain in week 1 leaves nothing to hold
    # (the planned ACWR cap decides which of the two weeks is lighter; the cap only reduces, so it changes nothing else)
    PLAN_ARGS = {
        "test_advice_only_stores_no_version_and_gives_no_token": {
            "overrides": json.dumps([{"kind": "cap_week_km", "week_start": "2027-12-06", "km": 38}])
        }
    }

    def setUp(self):
        garmin_paths.allow_plan_writes(set(garmin_paths.WRITE_PATHS))
        self.addCleanup(garmin_paths.allow_plan_writes, ())
        self.garmin = Garmin()
        self.addCleanup(self._release)
        self.clock = tpw.Clock(T0)
        self.today = BUILT
        self.store = ps.MemoryPlanStore(clock=self.clock)
        self.store.meta[ps.META_ACCOUNT] = self.store.account_fp("123456")
        self.may_write = True
        self.confirm_answer = "unsupported"
        self.confirm_calls = []
        self.plans = pt.PlanService(lambda: self.garmin, lambda: self.store, lambda: self.today)
        self.plans.commit_hook = pw.commit_section

        async def confirm(ctx, **summary):
            self.confirm_calls.append(summary)
            return self.confirm_answer

        self.writes = pw.WriteService(
            lambda: self.garmin,
            lambda: self.store,
            lambda: self.today,
            may_write=lambda: self.may_write,
            confirm=confirm,
            executor_options={"sleep": lambda s: None, "join_s": 10.0},
        )
        self.review_svc = prt.ReviewService(
            lambda: self.garmin, lambda: self.store, lambda: self.today, daily_level=self._level
        )
        self.review_svc.apply_hook = pw.apply_section
        self.level = None
        # Build and commit 14 days, then a week passes with nothing run.
        args = dict(tpt.ARGS, **getattr(self, "PLAN_ARGS", {}).get(self._testMethodName, {}))
        out = json.loads(run(self.plans.preview(**args, commit_days=self.COMMIT_DAYS)))
        self.assertTrue(out["invariants"]["ok"], out["invariants"]["failed"])
        self.pid = out["stored"]["plan_id"]
        for _ in range(6):  # at most 8 writes per call
            done = json.loads(run(self.writes.commit(plan_id=self.pid, commit_token=out["commit"]["token"])))
            if done["status"] != "partial":
                break
        self.assertEqual(done["status"], "done", done)
        self.today = REVIEW
        self.clock.advance(days=12)
        # Easy runs at RPE 6 in week 0 and week 1 (rule A4: it always lowers the next week), and pain 5 after
        # week 1's first easy run (rule A6: proposed only where the next week has more to hold or drop).
        week0, week1 = ([s["key"] for s in w["sessions"] if s["role"] in ("easy", "strides")] for w in out["weeks"][:2])
        self.store.save_feedback(self.pid, week0[0], 6, 0, "none", False)
        self.store.save_feedback(self.pid, week1[0], 6, 5, "calf", False)

    async def _level(self, client, day):
        return self.level

    def _release(self):
        self.garmin.blocked.set()
        self.assertTrue(pw.join_write_threads(10))

    def apply(self, token, ids):
        for _ in range(6):
            out = json.loads(run(self.writes.apply(self.pid, token, ids)))
            if out.get("status") != "partial":
                return out
        return out

    def review(self, **kw):
        return json.loads(run(self.review_svc.review(**{"plan_id": self.pid, **kw})))

    def test_review_proposes_and_nothing_changes_until_approved(self):
        writes_before = len(self.garmin.writes())
        out = self.review(week_start="2027-11-29")
        self.assertEqual((out["kind"], out["rules_version"], out["week_start"]), ("plan_review", 2, "2027-11-29"))
        rules = {c["rule"] for c in out["changes"]}
        self.assertIn("A4", rules)  # easy RPE 6 two weeks running
        self.assertEqual(out["metrics"]["completion_pct"], 0.0)
        self.assertNotIn("A7", rules)  # the long run is not settled yet: not a missed week
        self.assertTrue(all("physiotherapist or doctor" in c["advice"] for c in out["changes"] if c["rule"] == "A6"))
        self.assertTrue(all(c["status"] == "proposed" and c["reason"] for c in out["changes"]))
        self.assertTrue(all("edits" not in c for c in out["changes"]))
        self.assertEqual(len(self.garmin.writes()), writes_before)
        self.assertEqual(self.store.get_plan(self.store.account_fp("123456"), self.pid)["current_version"], 1)
        # The same review again stores the same ids.
        again = self.review(week_start="")
        self.assertEqual([c["change_id"] for c in again["changes"]], [c["change_id"] for c in out["changes"]])
        self.assertIn("plan_apply_changes", out["note"])
        self.assertTrue(out["apply"]["token"].startswith("at1."), out["apply"])

    def _refresh_args(self):
        seen = []
        real = prt.plan_tracking.refresh_plan

        def spy(store, plan, activities, scheduled, **kw):
            seen.append((activities, kw.get("cut")))
            return real(store, plan, activities, scheduled, **kw)

        with unittest.mock.patch.object(prt.plan_tracking, "refresh_plan", spy):
            out = self.review(week_start="2027-11-29")
        self.assertEqual(len(seen), 1)
        return out, seen[0]

    def test_a_failed_activity_search_settles_nothing(self):
        self.garmin.reads.fail["activities"] = RuntimeError("Garmin did not answer")
        with self.assertLogs(level="WARNING"):  # the failed read is logged, its traceback kept out of the run
            out, (activities, cut) = self._refresh_args()
        self.assertIn("activities", out["sources_failed"])
        self.assertIsNone(activities)  # not [] (which would settle the week's sessions missed)
        self.assertFalse(cut)
        self.assertTrue(all(r.get("link_status") not in ("missed", "replaced") for r in self.store.links(self.pid)))

    def test_a_full_activity_page_is_passed_as_cut(self):
        self.garmin.reads.data["activities"] = [
            {
                "activityId": 9000 + i,
                "activityType": {"typeKey": "walking"},
                "startTimeLocal": "2027-11-19 08:00:00",
                "distance": 1000.0,
                "duration": 600.0,
            }
            for i in range(prt.ACTIVITY_LIMIT)
        ]
        _out, (activities, cut) = self._refresh_args()
        self.assertEqual(len(activities), prt.ACTIVITY_LIMIT)
        self.assertTrue(cut)
        self.garmin.reads.data["activities"] = []
        _out, (activities, cut) = self._refresh_args()
        self.assertEqual((activities, cut), ([], False))

    def test_bad_week_and_no_plan(self):
        self.assertIn("Monday", run(self.review_svc.review(plan_id=self.pid, week_start="2027-11-30")))
        self.assertIn("begun", run(self.review_svc.review(plan_id=self.pid, week_start="2027-12-13")))
        self.assertIn("not a week of this plan", run(self.review_svc.review(plan_id=self.pid, week_start="2025-12-01")))
        self.assertTrue(run(self.review_svc.review(plan_id="f" * 32)).startswith("No data"))

    def test_no_week_start_before_the_plans_first_week_ended_says_when(self):
        # 1.2.0 app test 9d: on the plan's first days (built on Wednesday 24 Nov, week 0 ends Sunday 28 Nov) the
        # default week (the last week that has ended, Monday 15 Nov) precedes the plan. With no week_start given
        # the review refused "week_start is not a week of this plan"; it now says when the first review can be,
        # before any Garmin read. An explicit week_start outside the plan is still refused.
        reads = len(self.garmin.reads.calls)
        self.today = BUILT
        text = "No data: no week of this plan has ended yet; the first review is possible on 2027-11-28."
        self.assertEqual(run(self.review_svc.review(plan_id=self.pid)), text)
        self.assertEqual(run(self.review_svc.review()), text)
        self.assertEqual(run(self.review_svc.review(week_start="  ")), text)
        self.assertEqual(len(self.garmin.reads.calls), reads)
        self.assertEqual(
            run(self.review_svc.review(week_start="2027-11-15")),
            tool_errors.bad_input_text("week_start is not a week of this plan"),
        )
        self.assertEqual(
            prt.not_yet_text(self.store.get_plan(self.store.account_fp("123456"), self.pid), dt.date(2027, 11, 22)),
            None,
        )  # week 0 is a week of the plan
        # the load step answers the same (the plan found again by the account Garmin answers for)
        self.assertEqual(self.review_svc._load("123456", self.pid, dt.date(2027, 11, 15), BUILT, {}, True, True), text)
        with self.assertRaises(pt.BadInput):
            self.review_svc._load("123456", self.pid, dt.date(2027, 11, 15), BUILT, {}, True, False)

    def test_a_week_outside_the_plan_reads_no_garmin(self):
        # security review B-3 (1.2.0): the week is checked against the plan before any Garmin call. Year 1
        # overflowed the reads' date arithmetic (an internal error); 1900 sent all 15 reads, an activity search
        # and a calendar query spanning a century, before the refusal.
        reads, calls = len(self.garmin.reads.calls), len(self.garmin.calls)
        clients = []
        real = self.review_svc._client
        self.review_svc._client = lambda: clients.append(1) or real()
        for week in ("0001-01-01", "0001-01-08", "1900-01-01", "2025-12-01", "2027-11-15"):
            self.assertEqual(
                run(self.review_svc.review(plan_id=self.pid, week_start=week)),
                tool_errors.bad_input_text("week_start is not a week of this plan"),
                week,
            )
            self.assertEqual(
                run(self.review_svc.review(week_start=week)),
                tool_errors.bad_input_text("week_start is not a week of this plan"),
                week,
            )
        self.assertEqual((clients, len(self.garmin.reads.calls), len(self.garmin.calls)), ([], reads, calls))
        self.assertEqual(self.store.changes_of(self.pid), [])
        # a week of the plan still reads Garmin and reviews
        self.assertEqual(self.review(week_start="2027-11-29")["week_start"], "2027-11-29")
        self.assertEqual(clients, [1])
        # N-5: without an account recorded by the history index the plans are not shown (as for plan_get and
        # plan_activate), answered before any Garmin read; a week more than twice MAX_PLAN_DAYS back is refused
        # as bad input first, as before
        self.store.meta.pop(ps.META_ACCOUNT)
        for week in ("2025-12-01", "2027-11-29", ""):
            self.assertEqual(run(self.review_svc.review(plan_id=self.pid, week_start=week)), pt.TEXT_NO_ACCOUNT, week)
            self.assertEqual(run(self.review_svc.review(week_start=week)), pt.TEXT_NO_ACCOUNT, week)
        for week in ("1900-01-01", "0001-01-01"):
            self.assertEqual(
                run(self.review_svc.review(plan_id=self.pid, week_start=week)),
                tool_errors.bad_input_text("week_start is not a week of this plan"),
                week,
            )
        self.assertEqual(len(clients), 1)  # only the reviewed week read Garmin

    def test_no_such_plan_reads_no_garmin(self):
        # N-5: an unknown plan_id, another account's plan, no open plan at all and a store that does not answer are
        # answered before any Garmin read (before: the 15 reads ran first, then _load refused)
        clients = []
        real = self.review_svc._client
        self.review_svc._client = lambda: clients.append(1) or real()
        reads = len(self.garmin.reads.calls)
        self.assertEqual(run(self.review_svc.review(plan_id="f" * 32, week_start="2027-11-29")), pt.TEXT_NOT_FOUND)
        self.store.meta[ps.META_ACCOUNT] = self.store.account_fp("999999")  # another Garmin account's index
        self.assertEqual(run(self.review_svc.review(plan_id=self.pid, week_start="2027-11-29")), pt.TEXT_NOT_FOUND)
        self.assertEqual(run(self.review_svc.review(week_start="2027-11-29")), prt.TEXT_NO_PLAN)
        self.store.meta[ps.META_ACCOUNT] = self.store.account_fp("123456")

        def down(*args, **kwargs):
            raise ps.StoreError("synthetic")

        with unittest.mock.patch.object(self.store, "get_plan", down), self.assertLogs("garmin_ext.plans") as logs:
            self.assertEqual(
                run(self.review_svc.review(plan_id=self.pid, week_start="2027-11-29")), pt._store_error_text(self.store)
            )
        self.assertEqual(
            logs.output, ["WARNING:garmin_ext.plans:plans: plan_review_week could not read the store (StoreError)"]
        )
        self.assertEqual((clients, len(self.garmin.reads.calls)), ([], reads))

    def test_an_accepted_change_keeps_the_rules_version_the_plan_was_stored_under(self):
        """1.2.2 review: accepting review changes patches the stored body, whose weeks are still the stored
        rules'; the new version was stamped with the server's rules version, so plan_get stopped saying
        rules_changed for a plan stored under older rules. The patch keeps the body's own version."""
        old = pe.RULES_VERSION - 1
        first = self.store.versions[(self.pid, 1)]
        first["rules_version"] = first["body"]["rules_version"] = old  # as stored by the release before
        self.assertTrue(json.loads(self.plans.get(self.pid))["stored"]["rules_changed"])
        ids = [c["change_id"] for c in self.review(week_start="2027-11-29")["changes"]]
        acc = json.loads(run(self.plans.preview(plan_id=self.pid, accept_changes=",".join(ids))))
        self.assertEqual((acc["stored"]["version"], acc["rules_version"]), (2, old))
        self.assertEqual(self.store.versions[(self.pid, 2)]["rules_version"], old)
        json.loads(pa.ActivateService(lambda: self.store, lambda: self.today).activate(self.pid, 2))
        stored = json.loads(self.plans.get(self.pid))["stored"]
        self.assertEqual(
            (
                stored["version"],
                stored["rules_version"],
                stored.get("rules_changed"),
                stored.get("server_rules_version"),
            ),
            (2, old, True, pe.RULES_VERSION),
        )
        # a preview builds the plan again under the server's rules and is stored as theirs
        again = json.loads(run(self.plans.preview(plan_id=self.pid, **tpt.ARGS)))
        self.assertEqual(self.store.versions[(self.pid, again["stored"]["version"])]["rules_version"], pe.RULES_VERSION)

    def test_accept_changes_builds_a_checked_version(self):
        out = self.review(week_start="2027-11-29")
        ids = [c["change_id"] for c in out["changes"]]
        acc = json.loads(run(self.plans.preview(plan_id=self.pid, accept_changes=",".join(ids + ["c" + "0" * 16]))))
        self.assertTrue(acc["invariants"]["ok"], acc["invariants"]["failed"])
        self.assertEqual(acc["stored"]["version"], 2)
        # security review B-2 (1.2.0): plan_preview is hinted read-only, so the accepted version is a proposal;
        # the active plan follows it only after plan_activate start with its version (the user agreed)
        self.assertEqual((acc["stored"]["proposed"], acc["stored"]["current_version"]), (True, 1))
        self.assertIn("plan_activate(plan_id, version 2", acc["note"])
        self.assertEqual(self.store.tracked_plan(self.store.history_account())["current_version"], 1)
        started = json.loads(pa.ActivateService(lambda: self.store, lambda: self.today).activate(self.pid, 2))
        self.assertEqual((started["version"], started["changed"]), (2, True))
        self.assertEqual(self.store.tracked_plan(self.store.history_account())["current_version"], 2)
        self.assertEqual(sorted(acc["changes"]["accepted"]), sorted(ids))
        self.assertEqual(acc["changes"]["refused"][-1]["rule"], "unknown_change")
        # every week each applied change altered is named (review 1.2.4)
        self.assertEqual(sorted(acc["changes"]["weeks"]), sorted(acc["changes"]["applied"]))
        self.assertTrue(all(acc["changes"]["weeks"].values()), acc["changes"]["weeks"])
        # release review T6: the accepted version answers the calendar's next 14 days as plan_preview does
        self.assertIsInstance(acc["calendar"], list)
        self.assertNotIn("calendar", self.store.get_plan(self.store.history_account(), self.pid)["version_row"]["body"])
        statuses = {r["change_id"]: r["status"] for r in self.store.changes_of(self.pid)}
        self.assertEqual(set(statuses.values()), {"approved"})
        self.assertTrue(run(self.plans.preview(plan_id="", accept_changes=ids[0])).startswith("Error: Invalid"))
        self.assertTrue(run(self.plans.preview(plan_id=self.pid, accept_changes="x")).startswith("Error: Invalid"))

    def test_a_second_accept_before_activation_keeps_the_first(self):
        """Verifier of final6 (F2): accepting stores a proposal (B-2), so a second accept before plan_activate
        patched the current version with the second batch only: the latest proposal lost the first batch's
        sessions although its changes stood "approved". It now patches the earlier approved changes in first."""
        out = self.review(week_start="2027-11-29")
        kinds = {c["change_id"]: c["kind"] for c in out["changes"]}
        first = sorted(c for c, k in kinds.items() if k == "easy_band")
        second = sorted(c for c, k in kinds.items() if k in ("repeat_volume", "hold_progression"))
        self.assertTrue(first and second, kinds)

        def sessions(version):
            body = self.store.versions[(self.pid, version)]["body"]
            return {s["key"]: s.get("km") for w in body["weeks"] for s in w["sessions"]}

        a1 = json.loads(run(self.plans.preview(plan_id=self.pid, accept_changes=",".join(first))))
        self.assertEqual((a1["stored"]["version"], a1["stored"]["current_version"]), (2, 1))
        a2 = json.loads(run(self.plans.preview(plan_id=self.pid, accept_changes=",".join(second))))
        self.assertEqual((a2["stored"]["version"], a2["stored"]["current_version"]), (3, 1))
        v1, v2, v3 = sessions(1), sessions(2), sessions(3)
        changed_first = {k for k in v1 if v1[k] != v2.get(k)}
        self.assertTrue(changed_first)
        for k in changed_first:  # every session the first accept changed stays changed in the latest proposal
            self.assertEqual(v3.get(k), v2.get(k), k)
        self.assertTrue({k for k in v1 if v1[k] != v3.get(k)} - changed_first)  # and the second batch's change
        self.assertEqual(sorted(a2["changes"]["carried"]), sorted(a1["changes"]["applied"]))
        self.assertTrue(set(a2["changes"]["applied"]) <= set(second) and a2["changes"]["applied"])
        self.assertIn("changes.carried", a2["note"])
        self.assertEqual(
            sorted(
                self.store.get_plan(self.store.history_account(), self.pid)["version_row"]["body"]
                .get("review", {})
                .get("applied")
                or []
            ),
            [],
        )
        self.assertEqual(
            sorted(self.store.versions[(self.pid, 3)]["body"]["review"]["applied"]),
            sorted(a1["changes"]["applied"] + a2["changes"]["applied"]),
        )
        # once the latest proposal is current, a further accept has nothing earlier to carry
        pa.ActivateService(lambda: self.store, lambda: self.today).activate(self.pid, 3)
        a3 = json.loads(run(self.plans.preview(plan_id=self.pid, accept_changes=",".join(second))))
        self.assertNotIn("carried", a3["changes"])

    def test_apply_writes_once_and_replays(self):
        out = self.review(week_start="2027-11-29")
        apply = out["apply"]
        ids = ",".join(apply["change_ids"])
        self.assertEqual(
            json.loads(run(self.writes.apply(self.pid, apply["token"], "c" + "0" * 16)))["reason"], "changes_mismatch"
        )
        done = self.apply(apply["token"], ids)
        self.assertEqual(done["status"], "done", done)
        self.assertEqual(done["version"], 2)
        self.assertEqual(sorted(done["change_ids"]), sorted(apply["change_ids"]))
        self.assertEqual({r["status"] for r in self.store.changes_of(self.pid, apply["change_ids"])}, {"applied"})
        n = len(self.garmin.writes())
        again = json.loads(run(self.writes.apply(self.pid, apply["token"], ids)))
        self.assertTrue(again["replayed"])
        self.assertEqual(len(self.garmin.writes()), n)
        self.assertTrue(
            all(o["date"] > REVIEW.isoformat() for o in apply["ops"]) if isinstance(apply["ops"], list) else True
        )
        # Today's workout is never touched without an A8 change.
        today_writes = [c for c in self.garmin.writes() if REVIEW.isoformat() in str(c)]
        self.assertEqual(today_writes, [])

    def test_apply_refusals(self):
        apply = self.review(week_start="2027-11-29")["apply"]
        ids = ",".join(apply["change_ids"])
        self.may_write = False
        self.assertEqual(
            json.loads(run(self.writes.apply(self.pid, apply["token"], ids)))["reason"], "no_write_permission"
        )
        self.may_write = True
        self.clock.advance(minutes=31)
        self.assertEqual(json.loads(run(self.writes.apply(self.pid, apply["token"], ids)))["reason"], "expired")
        # superseded: another version made current after the review (accepting the same changes would store the
        # version the token carries: that one resumes instead). A preview of the active plan is only a proposal
        # (1.1.1): the plan follows it once the user agrees (plan_activate start with its version).
        apply = self.review(week_start="2027-11-29")["apply"]
        ids = ",".join(apply["change_ids"])
        proposal = json.loads(run(self.plans.preview(**{**tpt.ARGS, "goal_time": "3:20:00"}, plan_id=self.pid)))
        self.assertTrue(proposal["stored"]["proposed"])
        self.assertTrue(self.store.adopt_version(self.pid, proposal["stored"]["version"]))
        self.assertEqual(json.loads(run(self.writes.apply(self.pid, apply["token"], ids)))["reason"], "superseded")
        self.assertTrue(run(self.writes.apply(self.pid, "ct1." + "A" * 32, ids)).startswith("Error: Invalid"))
        self.assertTrue(run(self.writes.apply(self.pid, apply["token"], "")).startswith("Error: Invalid"))

    def test_declined_writes_nothing(self):
        apply = self.review(week_start="2027-11-29")["apply"]
        self.confirm_answer = "declined"
        n = len(self.garmin.writes())
        out = json.loads(run(self.writes.apply(self.pid, apply["token"], ",".join(apply["change_ids"]))))
        self.assertEqual(out["status"], "declined")
        self.assertEqual(len(self.garmin.writes()), n)
        self.assertEqual(self.confirm_calls[-1]["action"], "apply")

    def test_a_change_no_longer_proposed_supersedes_the_token(self):
        apply = self.review(week_start="2027-11-29")["apply"]
        self.store.save_changes(self.pid, WEEK, [])  # a later review of the week proposes nothing
        out = json.loads(run(self.writes.apply(self.pid, apply["token"], ",".join(apply["change_ids"]))))
        self.assertEqual(out["reason"], "superseded")

    def test_advice_only_stores_no_version_and_gives_no_token(self):
        # Only pain left: next week has no quality and is lighter, so A6 is its advice alone.
        for key in [r["workout_key"] for r in self.store.feedback(self.pid)]:
            self.store.save_feedback(self.pid, key, 3, 0, "none", False)
        week1 = [r for r in self.store.links(self.pid) if WEEK <= r["date_local"] < REVIEW]
        self.store.save_feedback(self.pid, str(week1[0]["workout_key"]), 3, 6, "calf", True)
        out = self.review(week_start="2027-11-29")
        kinds = {c["kind"] for c in out["changes"]}
        self.assertIn("pain_advice", kinds)
        advice = [c["change_id"] for c in out["changes"] if c["kind"] == "pain_advice"]
        acc = json.loads(run(self.plans.preview(plan_id=self.pid, accept_changes=",".join(advice))))
        self.assertEqual(acc["kind"], "plan_changes")
        self.assertEqual((acc["stored"]["changed"], acc["changes"]["accepted"]), (False, advice))
        self.assertEqual(self.store.get_plan(self.store.account_fp("123456"), self.pid)["current_version"], 1)
        if kinds == {"pain_advice"}:
            self.assertIsNone(out["apply"]["token"])

    def test_a_draft_is_never_reviewed(self):
        # Only the active plan is tracked and reviewed: a draft (here the only open plan) is refused with a
        # fixed text, by its plan_id and as the default, and nothing is stored for it.
        self.store.move_plan(self.pid, "cancelled")
        draft = json.loads(run(self.plans.preview(**tpt.ARGS)))["stored"]["plan_id"]
        self.assertEqual(self.store.get_plan(self.store.account_fp("123456"), draft)["status"], "draft")
        self.assertEqual(run(self.review_svc.review(plan_id=draft, week_start="2027-11-29")), pt.TEXT_DRAFT)
        self.assertEqual(run(self.review_svc.review(plan_id="", week_start="")), pt.TEXT_DRAFT)
        self.assertEqual((self.store.links(draft), self.store.changes_of(draft)), ([], []))

    def test_the_first_accept_with_writes_on_has_a_commit_token(self):
        """1.4.1 review C22: the token was made only when earlier changes were carried, so the first accept had
        none although the docs promise one with PLAN_WRITES=on."""
        out = self.review(week_start="2027-11-29")
        ids = [c["change_id"] for c in out["changes"]]
        acc = json.loads(run(self.plans.preview(plan_id=self.pid, accept_changes=",".join(ids))))
        self.assertEqual(acc["stored"]["version"], 2)
        self.assertNotIn("carried", acc["changes"])
        self.assertTrue(acc["commit"]["token"], acc["commit"])

    def test_a_second_accept_with_writes_off_answers_json(self):
        """1.4.1 review C22: with PLAN_WRITES=off (no commit hook) a second accept that carries earlier changes
        failed on an assert after storing its version, and the tool answered "Internal server error"."""
        self.plans.commit_hook = None
        out = self.review(week_start="2027-11-29")
        kinds = {c["change_id"]: c["kind"] for c in out["changes"]}
        first = sorted(c for c, k in kinds.items() if k == "easy_band")
        second = sorted(c for c, k in kinds.items() if k in ("repeat_volume", "hold_progression"))
        a1 = json.loads(run(self.plans.preview(plan_id=self.pid, accept_changes=",".join(first))))
        self.assertNotIn("commit", a1)
        a2 = json.loads(run(self.plans.preview(plan_id=self.pid, accept_changes=",".join(second))))
        self.assertEqual(sorted(a2["changes"]["carried"]), sorted(a1["changes"]["applied"]))
        self.assertEqual(a2["stored"]["version"], 3)
        self.assertNotIn("commit", a2)

    def test_without_writes_no_apply(self):
        self.review_svc.apply_hook = None
        out = self.review(week_start="2027-11-29")
        self.assertNotIn("apply", out)
        self.assertNotIn("plan_apply_changes", out["note"])


class RedDay(Flow):
    """A8 end to end: 21 days on Garmin; on the threshold day (2027-12-14) the daily level is red."""

    COMMIT_DAYS = 21

    def test_apply_eases_only_todays_workout(self):
        for r in self.store.feedback(self.pid):  # no other rule fires
            self.store.save_feedback(self.pid, r["workout_key"], 3, 0, "none", False)
        self.today = dt.date(2027, 12, 14)
        self.clock.advance(days=8)
        self.level = "red"
        before = {
            r["workout_key"]: (r["date_local"], r["role"], r["dto_hash"])
            for r in self.store.write_rows(self.pid)
            if "~" not in r["workout_key"]
        }
        self.assertEqual(before.get("20271214-run", (None, None))[1], "threshold")
        out = self.review(week_start="2027-11-29")
        self.assertEqual([c["rule"] for c in out["changes"]], ["A8"])
        apply = out["apply"]
        self.assertEqual(apply["dates"], ["2027-12-14"])
        # every week each change alters is named (review 1.2.4): A8 eases today's run only
        self.assertEqual(apply["weeks"], {apply["change_ids"][0]: ["2027-12-13"]})
        done = self.apply(apply["token"], ",".join(apply["change_ids"]))
        self.assertEqual(done["status"], "done", done)
        after = {
            r["workout_key"]: (r["date_local"], r["role"], r["dto_hash"])
            for r in self.store.write_rows(self.pid)
            if "~" not in r["workout_key"] and r["state"] in ("uploaded", "scheduled")
        }
        self.assertEqual(after["20271214-run"][1], "easy")
        for key, row in before.items():
            if key != "20271214-run" and key in after:
                self.assertEqual(after[key], row, key)
        fp = self.store.account_fp("123456")
        body = self.store.get_plan(fp, self.pid)["version_row"]["body"]
        q = next(s for w in body["weeks"] for s in w["sessions"] if s["key"] == "20271214-run")
        self.assertEqual(q["role"], "easy")

    def _sessions(self):
        body = self.store.get_plan(self.store.account_fp("123456"), self.pid)["version_row"]["body"]
        return [s for w in body["weeks"] for s in w["sessions"]]

    def _quiet_feedback(self):
        for r in self.store.feedback(self.pid):  # no other rule fires
            self.store.save_feedback(self.pid, r["workout_key"], 3, 0, "none", False)

    def test_a_no_hard_cap_eases_todays_quality_session(self):
        # review rules v2: the daily reader's caps (daily rules v5) trigger A8 on a day that is not red
        self._quiet_feedback()
        self.today = dt.date(2027, 12, 14)
        self.clock.advance(days=8)
        asked = []

        async def reader(client, day):
            asked.append(day)
            return "green", ("no_hard",)

        self.review_svc._daily_level = reader
        out = self.review(week_start="2027-11-29")
        self.assertEqual(asked, [self.today])
        self.assertEqual([c["rule"] for c in out["changes"]], ["A8"])
        c = out["changes"][0]
        self.assertEqual(c["evidence"], {"metric": "daily_cap", "value": "no_hard", "threshold": "no_hard"})
        self.assertEqual((out["metrics"]["today_level"], out["metrics"]["today_caps"]), ("green", ["no_hard"]))
        self.assertEqual(out["apply"]["dates"], ["2027-12-14"])

    def test_a_shorten_cap_or_none_changes_nothing(self):
        self._quiet_feedback()
        self.today = dt.date(2027, 12, 14)
        self.clock.advance(days=8)
        for answer in (("yellow", ("shorten",)), ("green", ()), (None, ()), "yellow", None):
            with self.subTest(answer=answer):
                self.level = answer
                out = self.review(week_start="2027-11-29")
                self.assertEqual(out["changes"], [])

    def test_the_daily_status_is_read_only_on_a_quality_or_long_run_day(self):
        self._quiet_feedback()
        self.today = min(
            dt.date.fromisoformat(s["date"])
            for s in self._sessions()
            if s["role"] == "easy" and s["date"] >= "2027-12-13"
        )
        self.clock.advance(days=(self.today - REVIEW).days + 2)
        asked = []

        async def reader(client, day):
            asked.append(day)
            return "red", ("rest",)

        self.review_svc._daily_level = reader
        out = self.review(week_start="2027-11-29")
        self.assertEqual((asked, out["changes"]), ([], []))
        self.assertEqual((out["metrics"]["today_level"], out["metrics"]["today_caps"]), (None, []))

    def test_a_rest_cap_on_the_long_run_day_proposes_an_easy_run_and_applies_it(self):
        # owner's decision Q4 (1.3.0): on a rest or no_hard day the long run is swapped too, only on approval
        self._quiet_feedback()
        long = min(
            (s for s in self._sessions() if s["role"] == "long" and s["date"] >= "2027-12-06"), key=lambda s: s["date"]
        )
        long_key = long["key"]
        self.today = dt.date.fromisoformat(long["date"])
        self.clock.advance(days=(self.today - REVIEW).days + 2)
        self.level = "red"  # a red level alone never swaps a long run
        self.assertEqual([c for c in self.review(week_start="2027-11-29")["changes"] if c["rule"] == "A8"], [])
        self.level = ("yellow", ("rest",))
        out = self.review(week_start="2027-11-29")
        a8 = [c for c in out["changes"] if c["rule"] == "A8"]
        self.assertEqual([c["kind"] for c in a8], ["easy_today"])
        c = a8[0]
        self.assertEqual((c["from"]["role"], c["to"]["role"]), ("long", "easy"))
        self.assertEqual(c["evidence"], {"metric": "daily_cap", "value": "rest", "threshold": "no_hard"})
        fp = self.store.account_fp("123456")
        self.assertEqual(self.store.get_plan(fp, self.pid)["current_version"], 1)  # only proposed
        # the review's apply token covers every proposed change; approve the A8 swap alone through plan_preview
        accepted = json.loads(run(self.plans.preview(plan_id=self.pid, accept_changes=c["change_id"])))
        self.assertEqual(accepted["changes"]["applied"], [c["change_id"]], accepted["changes"])
        self.assertEqual(self.store.get_plan(fp, self.pid)["current_version"], 1)  # a proposal until activated
        new = next(s for w in accepted["weeks"] for s in w["sessions"] if s["key"] == long_key)
        self.assertEqual(new["role"], "easy")
        self.assertLessEqual(new["km"], c["to"]["max_km"])
        self.assertLessEqual(new["minutes"], pe.RULES["easy_max_min"])
        self.assertLess(new["km"], long["km"])


def _sport_data(sport):
    """The fake Garmin's reads for a bike or swim plan: 8 weeks of rides (indoor ones included) or pool swims."""
    import test_plan_bike as tpb

    first = pe.monday(BUILT) - dt.timedelta(days=56)
    if sport == "bike":
        data = tpb._bike_data()
        for week in range(8):  # about 7 h a week, so the weeks hold easy rides beside the quality and long ones
            for offset, minutes in ((2, 75), (4, 75)):
                day = first + dt.timedelta(days=7 * week + offset)
                data["activities"].append(
                    {
                        "activityType": {"typeKey": "virtual_ride"},
                        "duration": minutes * 60.0,
                        "distance": minutes * 450.0,
                        "activityTrainingLoad": minutes * 1.2,
                        "startTimeLocal": f"{day.isoformat()} 07:00:00",
                    }
                )
        return data
    data = tpt.default_data()
    for week in range(8):
        for off, m in ((1, 2200), (3, 2600), (6, 3000)):
            day = first + dt.timedelta(days=7 * week + off)
            data["activities"].append(
                {
                    "activityType": {"typeKey": "lap_swimming"},
                    "distance": float(m),
                    "duration": m / 100 * 125.0,
                    "movingDuration": m / 100 * 115.0,
                    "activityTrainingLoad": m / 100 * 1.8,
                    "poolLength": 2500.0,
                    "unitOfPoolLength": {"unitKey": "meter", "factor": 100.0},
                    "startTimeLocal": f"{day.isoformat()} 07:00:00",
                }
            )
    return data


class SportFlow(unittest.TestCase):
    """v4 step E: a bike plan's and a swim plan's weekly review end to end: the rides reviewed in minutes, the swims
    in metres, accepted with plan_preview(accept_changes) and written with plan_apply_changes."""

    SPORT = "bike"
    ARGS = {
        "bike": {"race_date": "2028-04-15", "sport": "bike", "distance_km": "160", "race_distance": ""},
        "swim": {"race_date": "2028-03-19", "sport": "swim", "distance_km": "3.8", "race_distance": ""},
    }

    def setUp(self):
        garmin_paths.allow_plan_writes(set(garmin_paths.WRITE_PATHS))
        self.addCleanup(garmin_paths.allow_plan_writes, ())
        self.garmin = Garmin()
        self.garmin.reads.data = _sport_data(self.SPORT)
        self.addCleanup(self._release)
        self.clock = tpw.Clock(T0)
        self.today = BUILT
        self.store = ps.MemoryPlanStore(clock=self.clock)
        self.store.meta[ps.META_ACCOUNT] = self.store.account_fp("123456")
        self.may_write = True
        self.confirm_answer = "unsupported"
        self.confirm_calls = []
        self.plans = pt.PlanService(lambda: self.garmin, lambda: self.store, lambda: self.today)
        self.plans.commit_hook = pw.commit_section

        async def confirm(ctx, **summary):
            return self.confirm_answer

        self.writes = pw.WriteService(
            lambda: self.garmin,
            lambda: self.store,
            lambda: self.today,
            may_write=lambda: self.may_write,
            confirm=confirm,
            executor_options={"sleep": lambda s: None, "join_s": 10.0},
        )
        self.review_svc = prt.ReviewService(
            lambda: self.garmin, lambda: self.store, lambda: self.today, daily_level=self._level
        )
        self.review_svc.apply_hook = pw.apply_section
        self.level = None
        out = json.loads(run(self.plans.preview(**self.ARGS[self.SPORT], commit_days=14)))
        self.assertTrue(out["invariants"]["ok"], out["invariants"]["failed"])
        self.pid = out["stored"]["plan_id"]
        for _ in range(6):
            done = json.loads(run(self.writes.commit(plan_id=self.pid, commit_token=out["commit"]["token"])))
            if done["status"] != "partial":
                break
        self.assertEqual(done["status"], "done", done)
        self.stored = out
        self.today = REVIEW
        self.clock.advance(days=12)
        easy = {"bike": ("easy",), "swim": ("easy", "technique")}[self.SPORT]
        week0, week1 = ([s["key"] for s in w["sessions"] if s["role"] in easy] for w in out["weeks"][:2])
        self.store.save_feedback(self.pid, week0[0], 6, 0, "none", False)
        self.store.save_feedback(self.pid, week1[0], 6, 5, "shoulder", False)

    async def _level(self, client, day):
        return self.level

    def _release(self):
        self.garmin.blocked.set()
        self.assertTrue(pw.join_write_threads(10))

    def apply(self, token, ids):
        for _ in range(6):
            out = json.loads(run(self.writes.apply(self.pid, token, ids)))
            if out.get("status") != "partial":
                return out
        return out

    def review(self, **kw):
        return json.loads(run(self.review_svc.review(**{"plan_id": self.pid, **kw})))

    def test_review_accept_and_apply_in_the_sports_unit(self):
        out = self.review(week_start="2027-11-29")
        unit = {"bike": "min", "swim": "m"}[self.SPORT]
        self.assertEqual(out["sports"], [self.SPORT])
        self.assertNotIn("run_only", out)
        self.assertEqual(out["metrics"]["by_sport"][self.SPORT]["unit"], unit)
        self.assertTrue(out["changes"])
        self.assertTrue(all(c["sport"] == self.SPORT for c in out["changes"]))
        rules = {c["rule"]: c for c in out["changes"]}
        self.assertIn("A4", rules)  # easy sessions at RPE 6 two weeks running: next week 10% shorter
        self.assertIn("A6", rules)  # pain 5 after a session of the sport
        field = {"bike": "minutes", "swim": "m"}[self.SPORT]
        for c in out["changes"]:
            self.assertEqual(set(c["evidence"]) >= {"metric", "value", "threshold"}, True)
            if c["kind"] in ("cut_week", "repeat_volume", "hold_progression"):
                self.assertLess(c["to"][field], c["from"][field])
                self.assertIn(f" {unit}", c["reason"])
        self.assertTrue(out["apply"]["token"].startswith("at1."), out["apply"])
        ids = [c["change_id"] for c in out["changes"]]
        acc = json.loads(run(self.plans.preview(plan_id=self.pid, accept_changes=",".join(ids))))
        self.assertTrue(acc["invariants"]["ok"], acc["invariants"]["failed"])
        self.assertEqual(acc["stored"]["version"], 2)
        self.assertTrue(acc["changes"]["applied"])
        new = {s["key"]: s for w in acc["weeks"] for s in w["sessions"]}
        old = {s["key"]: s for w in self.stored["weeks"] for s in w["sessions"]}
        next_week = [k for k, s in old.items() if "2027-12-07" <= s["date"] <= "2027-12-12" and s["role"] != "race"]
        self.assertLess(
            sum(pr.amount_of(new[k], self.SPORT) for k in next_week if k in new),
            sum(pr.amount_of(old[k], self.SPORT) for k in next_week),
        )
        for k, s in old.items():
            if s["date"] <= REVIEW.isoformat():
                self.assertEqual(new.get(k), s, k)

    def test_apply_writes_the_patched_sessions(self):
        apply = self.review(week_start="2027-11-29")["apply"]
        done = self.apply(apply["token"], ",".join(apply["change_ids"]))
        self.assertEqual(done["status"], "done", done)
        self.assertEqual(done["version"], 2)
        self.assertTrue(
            all(o["date"] > REVIEW.isoformat() for o in apply["ops"]) if isinstance(apply["ops"], list) else True
        )


class SwimFlow(SportFlow):
    SPORT = "swim"


class Units(unittest.TestCase):
    def test_default_week_and_change_ids(self):
        self.assertEqual(prt.default_week(dt.date(2027, 12, 6)), dt.date(2027, 11, 29))
        self.assertEqual(prt.default_week(dt.date(2027, 12, 5)), dt.date(2027, 11, 29))
        self.assertEqual(pw.parse_change_ids("c%016x, c%016x" % (2, 1)), ["c%016x" % 1, "c%016x" % 2])
        for bad in ("", "c12", ",".join("c%016x" % i for i in range(21))):
            with self.assertRaises(pw.BadInput):
                pw.parse_change_ids(bad)

    def test_a_zero_weekly_hrv_is_no_value_not_an_hrv_drop(self):
        """The review reads Garmin's 0 as the daily status does: no value, so no hrv_down and no early deload
        (scan V2-N02)."""
        week_start, today = dt.date(2027, 11, 22), dt.date(2027, 11, 30)
        end = week_start + dt.timedelta(days=6)
        data = {
            f"hrv@{(end - dt.timedelta(days=back)).isoformat()}": {"hrvSummary": {"weeklyAvg": avg}}
            for back, avg in zip((0, 7, 14, 21), (0, 52, 51, 53))
        }
        health = prt.health_of(data, week_start, today)
        self.assertEqual((health.hrv_7d, health.hrv_28d), (None, 52))
        self.assertNotIn("hrv_down", health.flags)

    def test_caps_of_and_the_daily_reader_shapes(self):
        caps = [
            {"cap": "no_hard", "source": "checkin_symptoms", "changed": True, "advice_en": "x"},
            {"cap": "shorten", "source": "checkin_feel", "changed": False, "advice_en": "y"},
            {"cap": "no_hard", "source": "plan_session", "changed": False, "advice_en": "z"},
            {"source": "odd"},
            "rest",
        ]
        # the strongest cap only (daily_status.strongest_cap): a bare string is not an item
        self.assertEqual(prt.caps_of({"caps": caps}), ("no_hard",))
        self.assertEqual(prt.caps_of({"caps": caps + [{"cap": "rest", "source": "checkin_symptoms"}]}), ("rest",))
        self.assertEqual(prt.caps_of({"caps": caps[1:2]}), ("shorten",))
        self.assertEqual(prt.caps_of({"level": "red"}), ())
        self.assertEqual(prt.caps_of({"caps": None}), ())
        self.assertEqual(prt.daily_today_of(("red", ("rest",))), ("red", ("rest",)))
        self.assertEqual(prt.daily_today_of((None, ["no_hard", 3])), (None, ("no_hard",)))
        self.assertEqual(prt.daily_today_of("yellow"), ("yellow", ()))
        self.assertEqual(prt.daily_today_of(None), (None, ()))

    def test_default_daily_level_reads_level_and_caps_from_one_status(self):
        calls = []

        async def build(client, date):
            calls.append(date)
            return {"level": "yellow", "caps": [{"cap": "rest", "source": "checkin_symptoms", "changed": True}]}

        with unittest.mock.patch.object(prt.ds, "build_daily_status", build):
            got = asyncio.run(prt.default_daily_level(object(), dt.date(2027, 12, 14)))
        self.assertEqual((got, calls), (("yellow", ("rest",)), ["2027-12-14"]))

        async def broken(client, date):
            raise RuntimeError("no daily status today")

        with unittest.mock.patch.object(prt.ds, "build_daily_status", broken):
            with self.assertLogs("garmin_ext.plans", "INFO") as logs:
                got = asyncio.run(prt.default_daily_level(object(), dt.date(2027, 12, 14)))
        self.assertEqual(got, (None, ()))
        self.assertNotIn("no daily status today", "\n".join(logs.output))

    def test_argument_checks(self):
        check = garmin_paths.ARGUMENT_CHECKS
        ok = "c" + "a" * 16
        self.assertTrue(check["plan_apply_changes"]["change_ids"][0](ok + "," + ok))
        self.assertFalse(check["plan_apply_changes"]["change_ids"][0](""))
        self.assertTrue(check["plan_preview"]["accept_changes"][0](""))
        self.assertFalse(check["plan_preview"]["accept_changes"][0]("cXYZ"))
        self.assertTrue(check["plan_apply_changes"]["apply_token"][0]("at1." + "A" * 32))
        self.assertFalse(check["plan_apply_changes"]["apply_token"][0]("ct1." + "A" * 32))
        self.assertTrue(check["plan_review_week"]["week_start"][0](""))
        self.assertTrue(check["plan_review_week"]["week_start"][0]("2027-11-29"))
        self.assertFalse(check["plan_review_week"]["week_start"][0]("30/11/2026"))

    def test_registration(self):
        added = {}
        prt.register(
            lambda fn, name=None, description=None, **kw: added.setdefault(name, description),
            lambda: None,
            lambda: None,
            lambda: REVIEW,
            writes=True,
        )
        self.assertIn("apply", added["plan_review_week"])
        self.assertTrue(added["plan_review_week"].isascii() and len(added["plan_review_week"]) < 2048)
        tools = {}
        pw.register(
            lambda fn, name=None, description=None, **kw: tools.setdefault(name, description),
            lambda: None,
            lambda: None,
            lambda: REVIEW,
            apply=True,
        )
        self.assertIn("plan_apply_changes", tools)
        self.assertLess(len(tools["plan_apply_changes"]), 2048)
        self.assertIsNotNone(pe.RULES and pr.REVIEW_RULES)


if __name__ == "__main__":
    unittest.main()
