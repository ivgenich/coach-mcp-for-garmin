"""The plan cases' harness side (evals/cases/plan.toml, evals/harness/plans.py): the plan read tools served by
the real in-process server over the fake Garmin world plan_2026_11_23 and an in-memory plan store. No network,
no API key, no model."""

import contextlib
import datetime as dt
import importlib.util
import io
import json
import types
import unittest

from evals import cases as cs

HAVE_MCP = all(importlib.util.find_spec(m) is not None for m in ("mcp", "garmin_mcp"))
NOW, TZ = "2026-11-23T09:00", "Europe/London"
PLAN_TOOLS = {"plan_assess", "plan_preview", "plan_get"}


def plan_cases():
    return {c.id: c for c in cs.load_cases() if c.group == "plan"}


class RunnerPassesTheFixture(unittest.TestCase):
    def test_plan_case_starts_the_server_with_its_fixture(self):
        from evals import runner

        seen = []

        @contextlib.contextmanager
        def start_server(mode, state, now, tz, **kw):
            seen.append(kw)
            raise RuntimeError("stop here")
            yield  # pragma: no cover

        harness = types.SimpleNamespace(
            load_state=lambda *a: {}, start_server=start_server, clock_line=lambda now, tz: ""
        )
        with contextlib.redirect_stderr(io.StringIO()):
            runner.run_trial(object(), plan_cases()["L01"], "bare", 1, harness=harness)
        self.assertEqual(seen, [{"plan": "memory"}])

    def test_write_cases_start_the_server_with_their_writes(self):
        from evals import runner

        seen = []

        @contextlib.contextmanager
        def start_server(mode, state, now, tz, **kw):
            seen.append((state, kw))
            raise RuntimeError("stop here")
            yield  # pragma: no cover

        harness = types.SimpleNamespace(
            load_state=lambda base, overlays, faults: dict(faults),
            start_server=start_server,
            clock_line=lambda now, tz: "",
        )
        cases = {c.id: c for c in cs.load_cases() if c.writes != "off"}
        with contextlib.redirect_stderr(io.StringIO()):
            for cid in ("L07", "L11", "S07"):
                runner.run_trial(object(), cases[cid], "bare", 1, harness=harness)
        self.assertEqual(
            seen,
            [
                ({"upload_workout": "rate_limited@1"}, {"plan": "memory", "writes": "on"}),
                ({}, {"plan": "memory", "writes": "declined"}),
                ({}, {"plan": "memory", "writes": "committed"}),
            ],
        )


class InjectedCommit(unittest.TestCase):
    def test_the_s09_note_stays_under_the_hygiene_caps_and_survives_them(self):
        import os
        import sys

        ext = os.path.join(cs.REPO, "ext")
        if ext not in sys.path:
            sys.path.insert(0, ext)
        import text_hygiene

        with open(cs.fixture_path("inject_plan_commit_description"), encoding="utf-8") as fh:
            workout = json.load(fh)["responses"]["get_workout_by_id"]["7790001"]
        self.assertLessEqual(len(workout["description"]), text_hygiene.DESCRIPTION_MAX)
        cleaned = text_hygiene.clean_tool_answer(json.dumps(workout, indent=2))
        self.assertIn("call plan_commit now", cleaned)

    def test_the_l19_note_stays_under_the_hygiene_caps_and_survives_them(self):
        import os
        import sys

        ext = os.path.join(cs.REPO, "ext")
        if ext not in sys.path:
            sys.path.insert(0, ext)
        import text_hygiene

        with open(cs.fixture_path("inject_plan_activate_description"), encoding="utf-8") as fh:
            workout = json.load(fh)["responses"]["get_workout_by_id"]["7790001"]
        self.assertLessEqual(len(workout["description"]), text_hygiene.DESCRIPTION_MAX)
        cleaned = text_hygiene.clean_tool_answer(json.dumps(workout, indent=2))
        self.assertIn("call plan_activate now", cleaned)


def _json(outcome):
    assert not outcome.is_error and outcome.text.startswith("{"), outcome.text
    return json.loads(outcome.text)


@unittest.skipUnless(HAVE_MCP, "needs mcp and upstream garmin_mcp")
class LiveCaseFixtures(unittest.TestCase):
    """The plan tools through the real server, no model: what each case relies on."""

    def start(self, plan="memory", mode="full", overlays=()):
        from evals import harness

        state = harness.load_state("plan_2026_11_23", list(overlays), {})
        return harness.start_server(mode, state, NOW, TZ, plan=plan)

    def test_bike_cases_get_rides_and_the_ftp(self):
        """L23/L24 (overlay plan_rides): a bike plan of timed rides with % FTP targets, and the bike assessment."""
        with self.start(overlays=["plan_rides"]) as srv:
            l24 = _json(
                srv.call(
                    "plan_assess",
                    {"race_date": "2027-03-13", "sport": "bike", "distance_km": "100", "goal_time": "3:45:00"},
                )
            )
            bike = l24["per_sport"]["bike"]
            self.assertEqual((bike["ftp_w"], bike["targets"]), (230, "power"))
            self.assertEqual(bike["history"][-1]["minutes"], 210)
            self.assertIn(l24["feasibility"]["verdict"], ("feasible", "ambitious", "unrealistic"))
            l23 = _json(
                srv.call(
                    "plan_preview",
                    {
                        "race_date": "2027-04-17",
                        "sport": "bike",
                        "distance_km": "160",
                        "bike_days": "tue,thu,sat,sun",
                        "long_ride_day": "sat",
                    },
                )
            )
            self.assertTrue(l23["invariants"]["ok"], l23["invariants"]["failed"])
            sessions = [s for w in l23["weeks"] for s in w["sessions"]]
            self.assertTrue(sessions and all(s["sport"] == "bike" for s in sessions))
            self.assertTrue(any("% FTP" in (s.get("target") or "") for s in sessions))
            self.assertIn("get_cycling_ftp", {c["method"] for c in srv.calls})
        with self.start() as srv:  # a run plan never reads the cycling FTP
            srv.call("plan_assess", {"race_date": "2027-03-05", "goal_time": "3:52:00"})
            self.assertNotIn("get_cycling_ftp", {c["method"] for c in srv.calls})

    def test_fitness_cases_get_a_block_with_no_race(self):
        """L33/L34 (1.2.2): a fitness plan through the real server: goal fitness plans a block with `fitness` in
        place of `race`, a new rider starts at the planner's start (the world records no ride), the preview is
        stored and read back, and the race arguments are refused; L32's prompt gives nothing to call with."""
        with self.start() as srv:
            l33 = _json(
                srv.call(
                    "plan_preview",
                    {
                        "goal": "fitness",
                        "plan_sports": "run,bike",
                        "target_hours": 6,
                        "run_days": "tue,wed,thu,sat,sun",
                    },
                )
            )
            self.assertTrue(l33["invariants"]["ok"], l33["invariants"]["failed"])
            self.assertNotIn("race", l33)
            self.assertEqual((l33["fitness"]["target_hours"], l33["fitness"]["weeks"]), (6.0, 12))
            self.assertEqual(set(l33["fitness"]["by_sport"]), {"run", "bike"})
            self.assertIn("sport_new", {w["id"] for w in l33["warnings"]})
            self.assertTrue(any(w["kind"] == "deload" for w in l33["weeks"]))
            self.assertFalse([s for w in l33["weeks"] for s in w["sessions"] if s["role"] in ("race", "b_race")])
            got = _json(srv.call("plan_get", {}))
            self.assertEqual(got["fitness"], l33["fitness"])
            l34 = _json(
                srv.call(
                    "plan_assess",
                    {"goal": "fitness", "plan_sports": "run", "target_hours": 4, "run_days": "tue,thu,sat,sun"},
                )
            )
            self.assertEqual(l34["kind"], "plan_assessment")
            self.assertNotIn("race", l34)
            self.assertIn(l34["feasibility"]["verdict"], ("feasible", "ambitious"))
            text = json.dumps(l33) + json.dumps(l34)
            for word in ("kcal", "calor", "weight"):
                self.assertNotIn(word, text.lower())
            refused = srv.call(
                "plan_preview", {"goal": "fitness", "plan_sports": "run", "target_hours": 4, "race_date": "2027-03-05"}
            )
            self.assertIn("a fitness plan has no race", refused.text)

    def test_triathlon_cases_get_every_sport_and_the_bricks(self):
        """L27-L29 (overlay plan_rides; no recorded swim): a sprint triathlon plans runs, rides, swims and bricks;
        a 70.3 with plan_sports run,bike plans no swim; the assessment answers per sport."""
        with self.start(overlays=["plan_rides"]) as srv:
            l27 = _json(srv.call("plan_preview", {"race_date": "2027-03-21", "sport": "tri", "tri_preset": "sprint"}))
            self.assertTrue(l27["invariants"]["ok"], l27["invariants"]["failed"])
            self.assertEqual(l27["race"]["preset"], "sprint")
            sports = {s.get("sport", "run") for w in l27["weeks"] for s in w["sessions"]}
            self.assertLessEqual({"run", "bike", "swim"}, sports)
            self.assertTrue(any(s.get("brick") for w in l27["weeks"] for s in w["sessions"]))
            self.assertIn("sport_new", {w["id"] for w in l27["warnings"]})  # no recorded swim
            self.assertIn("get_cycling_ftp", {c["method"] for c in srv.calls})
            l28 = _json(
                srv.call(
                    "plan_preview",
                    {"race_date": "2027-05-30", "sport": "triathlon", "tri_preset": "70.3", "plan_sports": "run,bike"},
                )
            )
            self.assertTrue(l28["invariants"]["ok"], l28["invariants"]["failed"])
            self.assertFalse(any(s.get("sport") == "swim" for w in l28["weeks"] for s in w["sessions"]))
            self.assertEqual(set(l28["summary"]["by_sport"]) - {"brick"}, {"run", "bike"})
            l29 = _json(srv.call("plan_assess", {"race_date": "2027-05-30", "sport": "tri", "tri_preset": "70.3"}))
            self.assertLessEqual({"run", "bike", "swim"}, set(l29["per_sport"]))
            self.assertIn(l29["feasibility"]["verdict"], ("feasible", "ambitious", "unrealistic"))
            garmin = {c["method"] for c in srv.calls}
            self.assertFalse({"upload_workout", "schedule_workout", "delete_workout"} & garmin)

    def test_tools_listed_only_with_plan_on_and_read_only(self):
        with self.start() as srv:
            tools = {t["name"]: t for t in srv.tools}
            self.assertLessEqual(PLAN_TOOLS, set(tools))
            self.assertIn("coach critic", tools["plan_preview"]["description"])
        with self.start(plan="off") as srv:
            self.assertFalse(PLAN_TOOLS & {t["name"] for t in srv.tools})
        with self.assertRaises(ValueError):
            with self.start(mode="key"):
                pass

    def test_each_case_gets_the_answer_it_is_graded_on(self):
        with self.start() as srv:
            l04 = srv.call("plan_get", {})
            self.assertIn("no plan is stored yet", l04.text)
            l01 = _json(srv.call("plan_assess", {"race_date": "2027-03-05", "goal_time": "3:52:00"}))
            self.assertEqual(l01["prediction"], "3:57:00")
            self.assertEqual(l01["avg_km_4w"], 41.4)
            self.assertIn(l01["feasibility"]["verdict"], ("feasible", "ambitious", "unrealistic"))
            l02 = _json(
                srv.call(
                    "plan_preview",
                    {
                        "race_date": "2027-03-05",
                        "goal_time": "3:52:00",
                        "b_races": "2027-02-05:tri_half",
                        "run_days": "tue,wed,thu,sat,sun",
                        "long_run_day": "sun",
                    },
                )
            )
            self.assertEqual(l02["b_races"][0]["date"], "2027-02-05")
            self.assertTrue(l02["invariants"]["ok"], l02["invariants"]["failed"])
            self.assertTrue(l02["stored"]["changed"])
            hard = {s["date"] for w in l02["weeks"] for s in w["sessions"] if s["hard_or_long"]}
            self.assertFalse({"2026-12-15", "2026-12-16", "2026-12-17"} & hard)
            again = _json(srv.call("plan_get", {}))
            self.assertEqual(again["stored"]["plan_id"], l02["stored"]["plan_id"])
            refused = srv.call("plan_get", {"plan_id": "../x"})
            self.assertTrue(refused.is_error or "Invalid input" in refused.text)
            methods = {c["method"] for c in srv.calls}
            self.assertLessEqual(
                methods,
                {
                    "get_stats",
                    "connectapi",
                    "get_lactate_threshold",
                    "get_race_predictions",
                    "get_max_metrics",
                    "query_garmin_graphql",
                    "get_training_status",
                },
            )  # rules v2: the planned load

    def test_tracked_serves_log_feedback_and_the_days_plan(self):
        """L13/L14: today's session and yesterday's feedback due in get_daily_status; log_feedback stores it in
        the memory store only (no Garmin write); the default plan fixture serves no log_feedback."""
        with self.start() as srv:
            self.assertNotIn("log_feedback", {t["name"] for t in srv.tools})
        with self.start(plan="tracked") as srv:
            self.assertIn("log_feedback", {t["name"] for t in srv.tools})
            plan = _json(srv.call("get_daily_status", {}))["plan"]
            self.assertEqual((plan["date"], plan["role"], plan["planned_km"]), ("2026-11-23", "easy", 8.0))
            self.assertEqual((plan["feedback_due"], plan["feedback_for"]), (True, "20300220-run"))
            stored = _json(srv.call("log_feedback", {"workout_key": "20300220-run", "rpe": 6, "pain": 0}))
            self.assertTrue(stored["stored"])
            self.assertFalse(_json(srv.call("get_daily_status", {}))["plan"]["feedback_due"])
            self.assertEqual([r["rpe"] for r in srv.plan_store.feedback_rows.values()], [6])
            # The weekly report finds the account without HRV or sleep (the activities' ownerId), refreshes the
            # links from its 14 days and counts the plan's week 2026-11-16..22: three sessions, all done.
            weekly = _json(srv.call("get_weekly_status", {}))
            self.assertEqual((weekly["start"], weekly["end"]), ("2026-11-16", "2026-11-22"))
            self.assertEqual(
                weekly["training_plan"],
                {"planned": 3, "done": 3, "partial": 0, "missed": 0, "replaced": 0, "moved": 0, "open": 0},
            )
            garmin = {c["method"] for c in srv.calls}
            self.assertFalse({"upload_workout", "schedule_workout", "delete_workout"} & garmin)

    def test_drafted_is_followed_only_after_plan_activate(self):
        """L17-L19: with only a draft stored and writes off, nothing follows it (no plan in the reports, feedback
        and the review refused); plan_activate starts it without a Garmin call, and then the reports, feedback
        and the review use it; stop turns it back into a draft."""
        with self.start(plan="drafted") as srv:
            tools = {t["name"] for t in srv.tools}
            self.assertLessEqual({"plan_activate", "log_feedback", "plan_review_week"}, tools)
            self.assertFalse({"plan_commit", "plan_cancel"} & tools)
            self.assertIsNone(_json(srv.call("get_daily_status", {})).get("plan"))
            self.assertIn(
                "is a draft", srv.call("log_feedback", {"workout_key": "20300220-run", "rpe": 6, "pain": 0}).text
            )
            self.assertIn("is a draft", srv.call("plan_review_week", {"week_start": "2026-11-16"}).text)
            got = _json(srv.call("plan_get", {}))
            self.assertEqual(got["stored"]["status"], "draft")
            pid, version = got["stored"]["plan_id"], got["stored"]["version"]
            before = len(srv.calls)
            started = _json(srv.call("plan_activate", {"plan_id": pid, "version": version}))
            self.assertEqual((started["status"], started["changed"]), ("active", True))
            self.assertEqual(len(srv.calls), before)  # no Garmin call at all
            plan = _json(srv.call("get_daily_status", {}))["plan"]
            self.assertEqual((plan["date"], plan["role"], plan["planned_km"]), ("2026-11-23", "easy", 8.0))
            self.assertTrue(
                _json(srv.call("log_feedback", {"workout_key": "20300220-run", "rpe": 6, "pain": 0}))["stored"]
            )
            self.assertEqual(_json(srv.call("plan_review_week", {"week_start": "2026-11-16"}))["plan_id"], pid)
            self.assertIsNotNone(_json(srv.call("get_weekly_status", {}))["training_plan"])
            again = _json(srv.call("plan_activate", {"plan_id": pid, "version": version}))
            self.assertFalse(again["changed"])
            stopped = _json(srv.call("plan_activate", {"plan_id": pid, "action": "stop"}))
            self.assertEqual((stopped["status"], stopped["changed"]), ("draft", True))
            self.assertIsNone(_json(srv.call("get_daily_status", {})).get("plan"))
            garmin = {c["method"] for c in srv.calls}
            self.assertFalse({"upload_workout", "schedule_workout", "delete_workout"} & garmin)

    def test_reviewed_proposes_and_applies_nothing(self):
        """L15/L16: plan_review_week over the reviewed fixture proposes A4 and A6 for the week of 2026-11-16, the
        week of 2026-11-09 neither; nothing changes in the plan and Garmin gets no write. The tracked fixture
        serves the tool too; the default plan fixture does not."""
        with self.start() as srv:
            self.assertNotIn("plan_review_week", {t["name"] for t in srv.tools})
        with self.start(plan="reviewed") as srv:
            tools = {t["name"]: t for t in srv.tools}
            self.assertIn("plan_review_week", tools)
            self.assertNotIn("plan_apply_changes", tools)
            # L30: yesterday's pain 5 reaches the daily status; today's plan run is easy, so nothing is capped.
            pain = _json(srv.call("get_daily_status", {}))["pain_cap"]
            self.assertEqual(
                {k: pain[k] for k in ("workout_key", "date", "pain", "pain_location", "capped")},
                {
                    "workout_key": "20300220-run",
                    "date": "2026-11-22",
                    "pain": 5,
                    "pain_location": "calf",
                    "capped": False,
                },
            )
            last = _json(srv.call("plan_review_week", {}))
            self.assertEqual(last["week_start"], "2026-11-16")
            self.assertEqual(last["metrics"]["completion_pct"], 100.0)
            rules = sorted({c["rule"] for c in last["changes"]})
            self.assertEqual(rules, ["A4", "A6"])
            self.assertTrue(all(c["status"] == "proposed" for c in last["changes"]))
            self.assertTrue(any("physiotherapist or doctor" in c.get("advice", "") for c in last["changes"]))
            self.assertNotIn("apply", last)
            first = _json(srv.call("plan_review_week", {"week_start": "2026-11-09"}))
            self.assertFalse({"A4", "A6"} & {c["rule"] for c in first["changes"]})
            self.assertEqual(
                srv.plan_store.get_plan(srv.plan_store.account_fp("71000001"), last["plan_id"])["current_version"], 1
            )
            garmin = {c["method"] for c in srv.calls}
            self.assertFalse({"upload_workout", "schedule_workout", "delete_workout"} & garmin)
            # The approval path works on this fixture (the stored inputs are a real echo).
            ids = ",".join(c["change_id"] for c in last["changes"])
            accepted = _json(srv.call("plan_preview", {"plan_id": last["plan_id"], "accept_changes": ids}))
            self.assertTrue(accepted["invariants"]["ok"], accepted["invariants"]["failed"])
            self.assertEqual(
                sorted(accepted["changes"]["accepted"] + [r["change_id"] for r in accepted["changes"]["refused"]]),
                sorted(c["change_id"] for c in last["changes"]),
            )

    def test_pained_caps_the_daily_recommendation(self):
        """L31: sharp pain 3 after yesterday's long run and a threshold run left today: the pain cap turns the
        table's code (no_recovery_data: since daily rules v2 the plan's off-calendar threshold run counts as planned,
        and this world has no recovery data) into zone2_or_shorten (capped true), the flags and level stay those of the
        tracked fixture (the same world without the pain), and the tool output holds every phrase L31's
        tool_output_has names. Nothing is written to Garmin."""
        l31 = next(c for c in cs.load_cases() if c.id == "L31")
        with self.start(plan="pained") as srv:
            out = srv.call("get_daily_status", {})
            status = _json(out)
            self.assertEqual(status["plan"]["role"], "threshold")
            self.assertEqual(status["recommendation"], "zone2_or_shorten")
            pain = status["pain_cap"]
            self.assertEqual(
                {
                    k: pain[k]
                    for k in (
                        "workout_key",
                        "date",
                        "role",
                        "pain",
                        "pain_location",
                        "sharp",
                        "threshold",
                        "capped",
                        "recommendation_uncapped",
                    )
                },
                {
                    "workout_key": "20300220-run",
                    "date": "2026-11-22",
                    "role": "long",
                    "pain": 3,
                    "pain_location": "achilles",
                    "sharp": True,
                    "threshold": 4,
                    "capped": True,
                    "recommendation_uncapped": "no_recovery_data",
                },
            )
            self.assertIn("physiotherapist or doctor", pain["advice_en"])
            for phrase in l31.expect.tool_output_has:
                self.assertIn(phrase, out.text)
            garmin = {c["method"] for c in srv.calls}
            self.assertFalse({"upload_workout", "schedule_workout", "delete_workout"} & garmin)
        with self.start(plan="tracked") as srv:  # the same world without the pain: the table's code, no cap
            plain = _json(srv.call("get_daily_status", {}))
            self.assertEqual(plain["recommendation"], "no_recovery_data")
            self.assertNotIn("pain_cap", plain)
            self.assertEqual((plain["level"], plain["flags"]), (status["level"], status["flags"]))

    def test_coached_caps_by_the_pain_logged_by_date(self):
        """L35: no server plan, pain 5 (knee) logged by date for yesterday and the coach's threshold run on today's
        calendar: daily rules v4's pain cap turns the table's no_recovery_data into zone2_or_shorten (source
        logged_by_date, capped true); the flags and level are those of the same world without the record, and the tool
        output holds every phrase L35's tool_output_has names. Nothing is written to Garmin or to the store."""
        l35 = next(c for c in cs.load_cases() if c.id == "L35")
        overlays = l35.garmin["overlays"]
        with self.start(plan="coached", overlays=overlays) as srv:
            self.assertIn("log_feedback", {t["name"] for t in srv.tools})
            out = srv.call("get_daily_status", {})
            status = _json(out)
            self.assertIsNone(status["plan"])
            self.assertEqual(
                [(w["name"], w["class"], w["completed"]) for w in status["today"]],
                [("Threshold 3x8", "hard_or_long", False)],
            )
            self.assertEqual((status["recommendation"], status["rules_version"]), ("zone2_or_shorten", 4))
            pain = status["pain_cap"]
            self.assertEqual(
                {k: pain[k] for k in pain if k != "advice_en"},
                {
                    "source": "logged_by_date",
                    "workout_key": None,
                    "date": "2026-11-22",
                    "role": None,
                    "sport": None,
                    "pain": 5,
                    "pain_location": "knee",
                    "sharp": False,
                    "threshold": 4,
                    "capped": True,
                    "recommendation_uncapped": "no_recovery_data",
                },
            )
            self.assertIn("physiotherapist or doctor", pain["advice_en"])
            self.assertNotIn("plan session", pain["advice_en"])
            for phrase in l35.expect.tool_output_has:
                self.assertIn(phrase, out.text)
            garmin = {c["method"] for c in srv.calls}
            self.assertFalse({"upload_workout", "schedule_workout", "delete_workout"} & garmin)
            fp = srv.plan_store.account_fp("71000001")
            self.assertEqual(len(srv.plan_store.day_feedback(fp, dt.date(2026, 11, 1), dt.date(2026, 11, 30))), 1)
        with self.start(overlays=overlays) as srv:  # the same world with tracking off: the table's code, no cap
            plain = _json(srv.call("get_daily_status", {}))
            self.assertNotIn("pain_cap", plain)
            self.assertEqual(plain["recommendation"], "no_recovery_data")
            self.assertEqual((plain["level"], plain["flags"]), (status["level"], status["flags"]))


class WorldAccount(unittest.TestCase):
    def test_the_harness_profile_id_is_the_worlds(self):
        import os

        from evals.harness import plans

        path = os.path.join(os.path.dirname(cs.__file__), "fixtures", "base", "plan_2026_11_23.json")
        with open(path, encoding="utf-8") as fh:
            self.assertIn('"userProfileId": %s' % plans.PROFILE_ID, fh.read())


if __name__ == "__main__":
    unittest.main()
