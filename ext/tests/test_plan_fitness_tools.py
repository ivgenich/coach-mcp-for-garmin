"""Fitness plans through the tools (release 1.2.2): plan_assess and plan_preview with goal fitness, the stored
plan, tracking, the weekly review, accepted changes, the Garmin write ops and the workout DTOs. Fake Garmin and an
in-memory store; synthetic athletes only. Standard library only (the DTO checks need upstream garmin_mcp and skip
without it).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import importlib.util
import json
import unittest

import garmin_paths
import mcp2_compat
import plan_activate as pa
import plan_dto
import plan_fitness as pf
import plan_review_tools as prt
import plan_store as ps
import plan_tools as pt
import plan_tracking as tr
import plan_writes as pw
import test_plan_bike as tpb
import test_plan_fitness as tpf
import test_plan_tools as tpt

mcp2_compat.register_finder()
HAVE_UPSTREAM = importlib.util.find_spec("garmin_mcp") is not None and mcp2_compat._mcp_major() == "2"
UPSTREAM_SKIP = "needs upstream garmin_mcp on mcp 2.x"
D = dt.date
TODAY = tpt.TODAY  # Wednesday 2027-11-24: week 1 starts on Monday 2027-11-29
END = D(2028, 2, 20)
ARGS = {"goal": "fitness", "plan_sports": "run,bike", "target_hours": 9}
run = tpt.run


def bad(text):
    return f"Error: Invalid input: {text}. Fix the arguments and call the tool again."


class Base(unittest.TestCase):
    def setUp(self):
        self.client = tpt.FakeClient(tpb._bike_data())  # about 45 km of running and 4.5 h of riding a week
        self.store = ps.MemoryPlanStore()
        self.fp = self.store.account_fp("123456")
        self.store.meta[ps.META_ACCOUNT] = self.fp
        self.svc = pt.PlanService(lambda: self.client, lambda: self.store, lambda: TODAY)

    def preview(self, **kw):
        return json.loads(run(self.svc.preview(**{**ARGS, **kw})))


class Assess(Base):
    def test_the_assessment_has_the_block_and_no_race(self):
        out = json.loads(run(self.svc.assess(**ARGS)))
        self.assertEqual(out["kind"], "plan_assessment")
        self.assertNotIn("race", out)
        self.assertNotIn("weeks_to_race", out)
        fitness = out["fitness"]
        self.assertEqual(
            (fitness["target_hours"], fitness["end_date"], fitness["weeks"], out["weeks"]),
            (9.0, END.isoformat(), 12, 12),
        )
        self.assertEqual(set(fitness["by_sport"]), {"run", "bike"})
        self.assertEqual(set(out["per_sport"]), {"run", "bike"})
        self.assertEqual(out["per_sport"]["bike"]["ftp_w"], 240)
        self.assertIn(out["feasibility"]["verdict"], ("feasible", "ambitious"))
        self.assertIsNone(out["feasibility"].get("corrected_goal"))
        self.assertIn("cycling_ftp", self.client.calls)
        self.assertNotIn("IGNORE ME", json.dumps(out))

    def test_bad_arguments_answer_fixed_texts(self):
        cases = (
            ({"goal": "fitness"}, pf.TEXT_SPORTS),
            ({"goal": "fitness", "plan_sports": "run,row", "target_hours": 3}, pf.TEXT_SPORTS),
            ({"goal": "fitness", "plan_sports": "run"}, pf.TEXT_HOURS.format(lo=1, hi=14)),
            (
                {"goal": "fitness", "plan_sports": "run", "target_hours": 30},
                "target_hours must be a number from 1 to 14",
            ),
            (
                {"goal": "fitness", "plan_sports": "run", "target_hours": "lots"},
                "target_hours must be a number from 1 to 14",
            ),
            (
                {"goal": "fitness", "plan_sports": "run,bike", "target_hours": 1.5},
                "target_hours must be at least 2 for 2 sports (each sport at least 1 a week)",
            ),
            (
                {"goal": "fitness", "plan_sports": "run,swim", "sport_hours": "run:2"},
                pf.TEXT_SPORT_HOURS.format(lo=1, run=8, bike=12, swim=6),
            ),
            (
                {"goal": "fitness", "plan_sports": "run,bike", "sport_hours": "run=2,bike=3"},
                "sport_hours is 'sport:hours' items separated by commas, for example run:2,bike:3.5",
            ),
            (
                {"goal": "fitness", "plan_sports": "run,bike", "sport_hours": "run:2,bike:3", "target_hours": 8},
                pf.TEXT_SUM,
            ),
            (
                {"goal": "fitness", "plan_sports": "run", "target_hours": 3, "weeks": 40},
                "weeks must be a whole number from 4 to 24",
            ),
            (
                {"goal": "fitness", "plan_sports": "run", "target_hours": 3, "weeks": 6.5},
                "weeks must be a whole number from 4 to 24",
            ),
            (
                {"goal": "fitness", "plan_sports": "run", "target_hours": 3, "quality_per_week": 2},
                pf.TEXT_QUALITY.format(n=1),
            ),
            (
                {"goal": "fitness", "plan_sports": "bike", "target_hours": 3, "bike_quality": 2},
                pf.TEXT_QUALITY.format(n=1),
            ),
            (
                {"goal": "fitness", "plan_sports": "run", "target_hours": 3, "long_run_day": "funday"},
                "long_run_day must be a weekday name: mon, tue, wed, thu, fri, sat or sun",
            ),
            ({"goal": "diet", "plan_sports": "run", "target_hours": 3}, "goal must be race (the default) or fitness"),
            (
                {"race_date": "2028-05-01", "target_hours": 3},
                "target_hours, sport_hours and weeks are for a fitness plan (goal fitness)",
            ),
            (
                {"race_date": "2028-05-01", "weeks": 12},
                "target_hours, sport_hours and weeks are for a fitness plan (goal fitness)",
            ),
            ({}, "race_date must be a date written YYYY-MM-DD"),
        )
        for args, text in cases:
            with self.subTest(args=args):
                self.assertEqual(run(self.svc.assess(**args)), bad(text))

    def test_every_race_argument_is_refused(self):
        text = bad(pf.TEXT_RACE_FIELDS + "; the sports go in plan_sports, not sport")
        for extra in (
            {"race_date": "2028-05-01"},
            {"race_distance": "half"},
            {"goal_time": "1:45:00"},
            {"b_races": "2028-01-09:run"},
            {"course_id": "7"},
            {"distance_km": "12"},
            {"sport": "bike"},
            {"tri_preset": "sprint"},
            {"legs": "1.5,40,10"},
            {"brick_day": "sat"},
        ):
            with self.subTest(extra=extra):
                self.assertEqual(run(self.svc.assess(**ARGS, **extra)), text)

    def test_an_empty_race_date_passes_the_argument_check_and_a_bad_one_does_not(self):
        for tool in ("plan_assess", "plan_preview"):
            self.assertIsNone(garmin_paths.refused_argument(tool, {"race_date": ""}))
            self.assertIsNotNone(garmin_paths.refused_argument(tool, {"race_date": "2028-02-30"}))

    def test_the_inputs_of_each_sport_set(self):
        for sports, lead in (
            ("run", "run"),
            ("bike", "bike"),
            ("swim", "swim"),
            ("swim,bike", "bike"),
            ("bike,run,swim", "run"),
        ):
            with self.subTest(sports=sports):
                i = pt.plan_inputs(TODAY, goal="fitness", plan_sports=sports, target_hours=6 if "," in sports else 3)
                self.assertEqual((i.goal, i.sport, i.race_date), ("fitness", lead, pf.horizon(END)))
                self.assertEqual(set(i.plan_sports), set(sports.split(",")))
                self.assertEqual(pt.stored_day(i), END)
        split = pt.plan_inputs(
            TODAY,
            goal="FITNESS",
            plan_sports="run, bike",
            sport_hours="run:2.5, bike:4",
            weeks=8,
            quality_per_week=1,
            bike_quality=0,
            run_days="tue,thu,sat,sun",
            bike_days="wed,sat",
        )
        self.assertEqual((split.target_hours, split.sport_hours), (6.5, (("bike", 4.0), ("run", 2.5))))
        self.assertEqual(pf.block_end(split), pf.end_for(TODAY, 8))
        self.assertEqual((split.quality_given, split.quality_per_week, split.bike_quality), (("run", "bike"), 1, 0))
        self.assertEqual((split.run_days, split.bike_days, split.rest_days), ((1, 3, 5, 6), (2, 5), (0, 4)))
        race = pt.plan_inputs(TODAY, race_date="2028-02-25")
        self.assertEqual((race.goal, pt.stored_day(race)), ("race", D(2028, 2, 25)))


class Preview(Base):
    def test_the_preview_is_stored_to_its_last_day_and_read_back(self):
        out = self.preview()
        self.assertTrue(out["invariants"]["ok"], out["invariants"]["failed"])
        for key in ("race", "b_races", "race_pacing"):
            self.assertNotIn(key, out)
        self.assertEqual(out["inputs"]["goal"], "fitness")
        self.assertNotIn("race_date", out["inputs"])
        self.assertEqual(out["fitness"]["end_date"], END.isoformat())
        self.assertEqual(len(out["fitness"]["planned_hours"]), 12)
        self.assertTrue(out["window"])
        self.assertTrue(out["stored"]["changed"])
        self.assertIn(
            "dto_valid",
            out["invariants"]["checked"] + [x["id"] for x in out["invariants"]["not_enforced"]]
            if HAVE_UPSTREAM
            else out["invariants"]["checked"] + ["dto_valid"],
        )
        pid = out["stored"]["plan_id"]
        row = self.store.get_plan(self.fp, pid)
        self.assertEqual((row["race_date"], row["status"]), (END, "draft"))
        got = json.loads(self.svc.get(pid))
        self.assertEqual(got["fitness"], out["fitness"])
        self.assertNotIn("race", got)
        self.assertEqual(got["stored"]["status"], "draft")
        again = self.preview(plan_id=pid)
        self.assertEqual((again["stored"]["version"], again["stored"]["changed"]), (1, False))

    def test_another_target_makes_a_new_version_and_a_race_plan_keeps_its_goal(self):
        pid = self.preview()["stored"]["plan_id"]
        more = self.preview(plan_id=pid, target_hours=10)
        self.assertEqual((more["stored"]["version"], more["stored"]["changed"]), (2, True))
        self.assertEqual(self.store.get_plan(self.fp, pid)["race_date"], END)
        text = run(self.svc.preview(plan_id=pid, race_date="2028-02-25"))
        self.assertEqual(text, bad(pt.TEXT_GOAL_CHANGED))
        race = json.loads(run(self.svc.preview(race_date="2028-02-25")))
        text = run(self.svc.preview(plan_id=race["stored"]["plan_id"], **ARGS))
        self.assertEqual(text, bad(pt.TEXT_GOAL_CHANGED))

    def test_an_edit_is_applied_stored_and_carried(self):
        out = self.preview()
        easy = next(
            s for w in out["weeks"] if w["week"] == 2 for s in w["sessions"] if s["role"] == "easy" and "sport" not in s
        )
        edits = json.dumps([{"kind": "rest", "date": easy["date"], "sport": "run"}])
        edited = self.preview(plan_id=out["stored"]["plan_id"], overrides=edits)
        self.assertEqual(len(edited["overrides"]["applied"]), 1)
        self.assertTrue(edited["invariants"]["ok"], edited["invariants"]["failed"])
        self.assertFalse(
            [s for w in edited["weeks"] for s in w["sessions"] if s["date"] == easy["date"] and "sport" not in s]
        )
        self.assertEqual(edited["what_if"], [])
        kept = self.preview(plan_id=out["stored"]["plan_id"])
        self.assertEqual(len(kept["inputs"]["overrides"]), 1)

    def test_a_later_preview_of_the_plan_rolls_the_block_on(self):
        """The rolling block: the same plan_id previewed in week 10 keeps the week grid (week numbers, deloads)
        and plans to a new last day, 12 weeks on; the store follows the new last day."""
        first = self.preview()
        pid = first["stored"]["plan_id"]
        later = D(2028, 2, 2)  # Wednesday of week 10
        data = tpb._bike_data()
        data[f"stats:{later.isoformat()}"] = {"userProfileId": 123456}
        svc = pt.PlanService(lambda: tpt.FakeClient(data), lambda: self.store, lambda: later)
        out = json.loads(run(svc.preview(plan_id=pid, **ARGS)))
        self.assertTrue(out["invariants"]["ok"], out["invariants"]["failed"])
        new_end = pf.end_for(later, 12)
        self.assertEqual(out["fitness"]["end_date"], new_end.isoformat())
        self.assertEqual(self.store.get_plan(self.fp, pid)["race_date"], new_end)
        self.assertEqual(out["stored"]["version"], 2)
        weeks = {w["week"]: w for w in out["weeks"]}
        self.assertEqual(max(weeks), 22)
        was = {w["week"]: (w["start"], w["kind"]) for w in first["weeks"]}
        for n in (10, 11, 12):
            self.assertEqual((weeks[n]["start"], weeks[n]["kind"]), was[n])
        self.assertEqual(
            [weeks[n]["kind"] for n in range(13, 21)], ["normal"] * 3 + ["deload"] + ["normal"] * 3 + ["deload"]
        )
        self.assertTrue(all(weeks[n]["phase"] == "build" for n in range(10, 23)))


class ActiveFitnessPlan(Base):
    """A fitness plan followed: activation, the day's session, the week's counts, the review and its changes."""

    def setUp(self):
        super().setUp()
        self.out = self.preview()
        self.pid = self.out["stored"]["plan_id"]

    def activate(self, today=TODAY, **kw):
        svc = pa.ActivateService(lambda: self.store, lambda: today)
        return svc.activate(**{"plan_id": self.pid, "version": 1, "action": "start", **kw})

    def test_the_plan_starts_and_ends_on_its_last_day(self):
        started = json.loads(self.activate())
        self.assertEqual((started["status"], started["changed"]), ("active", True))
        self.assertEqual(self.store.finish_past(END), 0)
        self.assertEqual(self.store.get_plan(self.fp, self.pid)["status"], "active")
        self.assertEqual(self.store.finish_past(END + dt.timedelta(days=1)), 1)
        self.assertEqual(self.store.get_plan(self.fp, self.pid)["status"], "finished")

    def test_a_block_that_is_over_cannot_be_started(self):
        self.assertEqual(self.activate(today=END + dt.timedelta(days=1)), pa.TEXT_PAST_RACE)
        self.assertIn("a fitness plan: its last day", pa.TEXT_PAST_RACE)

    def test_tracking_reads_the_days_and_the_week_by_sport(self):
        self.store.move_plan(self.pid, "active", TODAY)
        sessions = [s for w in self.out["weeks"] if w["week"] == 1 for s in w["sessions"]]
        two = next(d for d in sorted({s["date"] for s in sessions}) if sum(1 for s in sessions if s["date"] == d) == 2)
        today = tr.today_plan(self.store, self.fp, D.fromisoformat(two))
        self.assertEqual(sorted(p["sport"] for p in today["plans"]), ["bike", "run"])
        week = tr.week_counts(self.store, self.fp, D(2027, 11, 29))
        self.assertEqual(week["planned"], len(sessions))
        self.assertEqual(set(week["by_sport"]), {"run", "bike"})

    def review(self):
        day = D(2027, 12, 6)  # the Monday after week 1

        class Reads(type(self.client)):
            def get_hrv_data(self, d):
                return {}

            def get_sleep_data(self, d):
                return {}

        data = tpb._bike_data()
        data[f"stats:{day.isoformat()}"] = {"userProfileId": 123456}
        reads = Reads(data)
        service = prt.ReviewService(
            lambda: reads, lambda: self.store, lambda: day, daily_level=lambda c, d: asyncio.sleep(0, None)
        )
        return reads, json.loads(run(service.review(plan_id=self.pid, week_start="2027-11-29")))

    def test_the_weekly_review_and_an_accepted_change(self):
        self.store.move_plan(self.pid, "active", TODAY)
        reads, review = self.review()
        self.assertEqual(review["kind"], "plan_review")
        self.assertEqual(review["sports"], ["run", "bike"])
        self.assertEqual(review["metrics"]["by_sport"]["bike"]["unit"], "min")
        self.assertTrue(review["changes"])  # nothing was done in week 1: next week repeats or is cut
        self.assertTrue(all(c["sport"] in ("run", "bike") for c in review["changes"]))
        ids = ",".join(c["change_id"] for c in review["changes"])
        svc = pt.PlanService(lambda: reads, lambda: self.store, lambda: D(2027, 12, 6))
        out = json.loads(run(svc.preview(plan_id=self.pid, accept_changes=ids)))
        self.assertEqual(out["kind"], "training_plan", out)
        self.assertTrue(out["changes"]["accepted"], out["changes"])
        self.assertTrue(out["invariants"]["ok"], out["invariants"]["failed"])
        self.assertNotIn("race", out)
        self.assertEqual(out["fitness"]["end_date"], END.isoformat())
        self.assertEqual(out["inputs"]["goal"], "fitness")
        self.assertTrue(out["stored"]["proposed"])
        self.assertEqual(self.store.get_plan(self.fp, self.pid)["race_date"], END)
        was = {w["week"]: w for w in self.out["weeks"]}[2]
        now = {w["week"]: w for w in out["weeks"]}[2]
        self.assertLessEqual(now["planned_km"], was["planned_km"])
        self.assertLessEqual(now["sports"]["bike"]["planned"], was["sports"]["bike"]["planned"])


class Writes(unittest.TestCase):
    """The golden fitness plans as Garmin write ops: every session of every planned sport once, none a race."""

    def test_every_session_is_offered_once_in_its_own_sport(self):
        sport_type = {"swim": "swimming", "bike": "cycling", "run": "running"}
        for name in tpf.GOLDEN:
            with self.subTest(plan=name):
                plan = tpf.answer(name)
                sports = pw.written_sports(plan)
                self.assertEqual(set(sports), set(plan["inputs"]["plan_sports"]))
                ops = pw.commit_ops(
                    plan, [], today=tpf.TODAY, days=400, tag="abcd1234", plan_id="0" * 32, fixed_hard=(), lt_speed=None
                )["ops"]
                want = [
                    s["key"]
                    for w in plan["weeks"]
                    for s in w["sessions"]
                    if s.get("steps") and s["date"] >= tpf.TODAY.isoformat()
                ]
                self.assertEqual(sorted(o["key"] for o in ops), sorted(want))
                self.assertTrue(all(o["op"] == "create" for o in ops))
                for o in ops:
                    self.assertEqual(o["dto"]["sportType"]["sportTypeKey"], sport_type[o["key"][9:]])

    def test_the_commit_section_issues_a_token_for_a_stored_fitness_plan(self):
        import types

        import test_plan_writes as tpw

        plan = tpf.answer("G19")
        store = ps.MemoryPlanStore()
        fp = store.account_fp(tpw.PROFILE)
        pid, version, _ = store.save_preview(
            fp, None, D.fromisoformat(plan["fitness"]["end_date"]), 4, plan["inputs"], plan, plan["content_hash"]
        )
        snap = types.SimpleNamespace(fixed=(), lt_speed_mps=None)
        commit = pw.commit_section(store, plan, snap, {"plan_id": pid, "version": version}, tpf.TODAY, 7, tpw.PROFILE)
        self.assertTrue(commit["token"], commit)
        self.assertEqual(
            {o["date"] for o in commit["ops"]}
            - {s["date"] for w in plan["weeks"] if w["week"] == 1 for s in w["sessions"]},
            set(),
        )


@unittest.skipUnless(HAVE_UPSTREAM, UPSTREAM_SKIP)
class Dtos(unittest.TestCase):
    def test_every_session_is_a_valid_workout_and_the_daily_classifier_agrees(self):
        for name in tpf.GOLDEN:
            with self.subTest(plan=name):
                snap = tpf.GOLDEN[name]["snapshot"]
                checks = plan_dto.check_plan(tpf.answer(name), snap.lt_speed_mps, snap.ftp_w)
                self.assertEqual(
                    [(c["id"], c["ok"]) for c in checks], [("dto_valid", True), ("cross_engine", True)], checks
                )


class DtosBuild(unittest.TestCase):
    def test_every_session_with_steps_builds_a_workout_named_for_its_role(self):
        for name in tpf.GOLDEN:
            with self.subTest(plan=name):
                plan = tpf.answer(name)
                with_steps = [s for w in plan["weeks"] for s in w["sessions"] if s.get("steps")]
                dtos = plan_dto.session_dtos(plan)
                self.assertEqual(len(dtos), len(with_steps))
                for s, dto in dtos:
                    self.assertTrue(dto["workoutName"].startswith(plan_dto.NAME_PREFIX + " "), s["key"])
                    self.assertNotIn("ace", dto["workoutName"].lower().replace("pace", ""), s["key"])
                    self.assertTrue(dto["workoutSegments"][0]["workoutSteps"], s["key"])


class Registration(unittest.TestCase):
    def setUp(self):
        self.added = {}

        def adder(fn, name=None, description=None, **kwargs):
            self.added[name] = (fn, description)
            return fn

        self.adder = adder

    def test_both_tools_take_the_fitness_arguments_with_and_without_writes(self):
        for writes in (False, True):
            self.added.clear()
            pt.register(
                self.adder,
                None,
                lambda: tpt.FakeClient(),
                writes=writes,
                store=ps.MemoryPlanStore(),
                today=lambda: TODAY,
            )
            for tool in ("plan_assess", "plan_preview"):
                names = self.added[tool][0].__code__.co_varnames
                for arg in ("goal", "target_hours", "sport_hours", "weeks"):
                    self.assertIn(arg, names, (tool, writes))

    def test_the_registered_tools_plan_a_fitness_block(self):
        store = ps.MemoryPlanStore()
        store.meta[ps.META_ACCOUNT] = store.account_fp("123456")
        pt.register(self.adder, None, lambda: tpt.FakeClient(), store=store, today=lambda: TODAY)
        out = json.loads(run(self.added["plan_preview"][0](goal="fitness", plan_sports="run", target_hours=5)))
        self.assertEqual(out["fitness"]["target_hours"], 5.0)
        self.assertIn(
            "plan_assessment", run(self.added["plan_assess"][0](goal="fitness", plan_sports="run", target_hours=5))
        )

    def test_the_descriptions_say_what_a_fitness_plan_is(self):
        for text in (pt.ASSESS_DESCRIPTION, pt.PREVIEW_DESCRIPTION):
            self.assertTrue(text.isascii())
            for said in (
                "goal fitness",
                "plan_sports any of run,bike,swim",
                "target_hours 1 to 14",
                "sport_hours 'run:2,bike:3'",
                "weeks 4 to 24",
                "no taper, peak or race week",
                "target_beyond_block",
                "training only",
            ):
                self.assertIn(said, text)
            for word in ("weight", "calor", "kcal"):
                self.assertNotIn(word, text.lower())

    def test_the_description_numbers_are_the_rules(self):
        fr = pf.FITNESS_RULES
        self.assertEqual(fr["target_hours"], [1.0, 14.0])
        self.assertEqual(fr["block_weeks_range"], [4, 24])
        self.assertEqual(fr["block_weeks"], 12)
        self.assertEqual((fr["sport_hours_min"], fr["sport_hours_max"]), (1.0, {"run": 8.0, "bike": 12.0, "swim": 6.0}))
        self.assertEqual(fr["quality_max"], 1)


class ContinuedAfterTheBlock(ActiveFitnessPlan):
    """1.2.2 review: the plan's own warning says "preview the plan again when the block ends", but the day after
    its last day the active plan is finished, and plan_preview with its plan_id answered "there is no open plan
    with this plan_id". A finished fitness plan is continued by that preview for CONTINUE_DAYS after its last
    day; later the answer says to start a new plan. A race plan that is over stays over."""

    def later(self, day, **kw):
        data = tpb._bike_data()
        data[f"stats:{day.isoformat()}"] = {"userProfileId": 123456}
        svc = pt.PlanService(lambda: tpt.FakeClient(data), lambda: self.store, lambda: day)
        return json.loads(run(svc.preview(**{"plan_id": self.pid, **ARGS, **kw})))

    def finished(self, day):
        self.store.move_plan(self.pid, "active", TODAY)
        self.assertEqual(self.store.finish_past(day), 1)
        self.assertEqual(self.store.get_plan(self.fp, self.pid)["status"], "finished")

    def test_the_day_after_the_block_the_plan_goes_on(self):
        for days in (1, 10, pf.CONTINUE_DAYS):
            with self.subTest(days=days):
                self.setUp()
                day = END + dt.timedelta(days=days)
                self.finished(day)
                out = self.later(day)
                self.assertTrue(out["invariants"]["ok"], out["invariants"]["failed"])
                self.assertEqual(out["stored"], {"plan_id": self.pid, "version": 2, "changed": True, "continued": True})
                self.assertIn(pt.NOTE_CONTINUED.format(version=2), out["note"])
                row = self.store.get_plan(self.fp, self.pid)
                self.assertEqual((row["status"], row["current_version"], row["ended_at"]), ("draft", 2, None))
                self.assertEqual(row["race_date"], pf.end_for(day, 12))
                # the week grid of the first block goes on: week 13 is the week after its last one
                weeks = {w["week"]: D.fromisoformat(w["start"]) for w in out["weeks"]}
                self.assertEqual(max(weeks) - min(weeks) + 1, len(weeks))
                self.assertIn(min(weeks), (13 + (days - 1) // 7, 14 + (days - 1) // 7))
                for number, start in weeks.items():
                    self.assertEqual(start, END + dt.timedelta(days=1 + 7 * (number - 13)), number)
                started = json.loads(self.activate(today=day, version=2))
                self.assertEqual((started["status"], started["changed"]), ("active", True))

    def test_after_the_window_the_answer_says_to_start_a_new_plan(self):
        day = END + dt.timedelta(days=pf.CONTINUE_DAYS + 1)
        self.finished(day)
        out = self.later(day)
        why = pt.WHY_FITNESS_OVER.format(days=28, end=END.isoformat())
        self.assertEqual(
            why, "this fitness plan ended more than 28 days ago (on 2028-02-20): leave plan_id out to start a new plan"
        )
        self.assertEqual(out["stored"], {"plan_id": None, "version": None, "changed": False, "why": why})
        self.assertIn(f"The preview was not stored: {why}.", out["note"])
        self.assertEqual(self.store.get_plan(self.fp, self.pid)["status"], "finished")
        self.assertEqual([w["week"] for w in out["weeks"]], list(range(1, 13)))  # a new plan's own weeks

    def test_a_finished_race_plan_stays_over(self):
        race = {"race_date": "2028-03-05", "race_distance": "half"}
        out = json.loads(run(self.svc.preview(**race)))
        pid = out["stored"]["plan_id"]
        self.store.move_plan(pid, "finished")  # its race is over
        again = json.loads(run(self.svc.preview(plan_id=pid, **race)))
        self.assertEqual(again["stored"]["why"], "there is no open plan with this plan_id for this Garmin account")
        self.assertEqual(self.store.get_plan(self.fp, pid)["status"], "finished")
        # nor does a fitness preview reopen it
        fit = self.preview(plan_id=pid)
        self.assertEqual(fit["stored"]["why"], "there is no open plan with this plan_id for this Garmin account")
        self.assertEqual(self.store.get_plan(self.fp, pid)["status"], "finished")

    def test_the_store_reopens_only_within_the_day_given(self):
        self.finished(END + dt.timedelta(days=1))
        v = self.store.get_plan(self.fp, self.pid)["version_row"]
        args = (self.fp, self.pid, END + dt.timedelta(days=84), 5, v["inputs"], v["body"], "f" * 64)
        with self.assertRaises(ps.PlanNotFound):
            self.store.save_preview(*args)
        with self.assertRaises(ps.PlanNotFound):
            self.store.save_preview(*args, reopen_since=END + dt.timedelta(days=1))
        self.assertEqual(self.store.save_preview(*args, reopen_since=END), (self.pid, 2, True))
        self.assertEqual(self.store.get_plan(self.fp, self.pid)["status"], "draft")


if __name__ == "__main__":
    unittest.main()
