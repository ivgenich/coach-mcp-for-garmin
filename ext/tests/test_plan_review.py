"""plan_review: the weekly review rules A1-A8 at their boundaries, and accepted changes as a new plan version.
Standard library only."""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import hashlib
import json
import unittest

import plan_engine as pe
import plan_review as pr
import test_plan_fitness as tpf

PID = "a" * 32
W = dt.date(2027, 11, 29)  # the reviewed week
PREV = W - dt.timedelta(days=7)
NEXT = W + dt.timedelta(days=7)
TODAY = NEXT  # the Monday after the reviewed week


def _s(key, day, role, km, minutes):
    return {
        "key": key,
        "date": day.isoformat(),
        "role": role,
        "km": km,
        "minutes": minutes,
        "hard_or_long": role not in ("easy", "strides"),
    }


def _k(start, days):
    return pe.session_key(start + dt.timedelta(days=days))


def _week(n, start, scale=1.0):
    return {
        "week": n,
        "start": start.isoformat(),
        "end": (start + dt.timedelta(days=6)).isoformat(),
        "kind": "normal",
        "sessions": [
            _s(_k(start, 1), start + dt.timedelta(days=1), "easy", round(10 * scale, 1), 60),
            _s(_k(start, 2), start + dt.timedelta(days=2), "threshold", round(10 * scale, 1), 50),
            _s(_k(start, 4), start + dt.timedelta(days=4), "easy", round(10 * scale, 1), 60),
            _s(_k(start, 6), start + dt.timedelta(days=6), "long", round(20 * scale, 1), 120),
        ],
    }


def body():
    return {"weeks": [_week(1, PREV), _week(2, W), _week(3, NEXT, 1.1)], "inputs": {}}


class Review(unittest.TestCase):
    """Every session of both weeks done at its planned km, RPE 4, no pain, neutral health: no change."""

    def setUp(self):
        self.links, self.linked, self.runs, self.feedback = {}, {}, {}, {}
        aid = 100
        for w in body()["weeks"][:2]:
            for s in w["sessions"]:
                aid += 1
                self.links[s["key"]] = "done"
                self.linked[s["key"]] = aid
                self.runs[aid] = pr.Run(pr.Km(s["km"]), pe.MetersPerSecond(3.0))
                self.feedback[s["key"]] = pr.Feedback(4, 0, False)
        self.health = pr.Health()
        self.today = TODAY

    def review(self, **kw):
        return pr.review_week(
            PID, body(), W, self.today, self.links, self.linked, self.runs, self.feedback, kw.get("health", self.health)
        )

    def kinds(self, **kw):
        return sorted((c["rule"], c["kind"]) for c in self.review(**kw)["changes"])

    def run_km(self, key, km):
        self.runs[self.linked[key]] = dataclasses.replace(self.runs[self.linked[key]], km=pr.Km(km))

    def test_quiet_week_has_no_change(self):
        out = self.review()
        self.assertEqual(out["changes"], [])
        self.assertEqual(out["metrics"]["completion_pct"], 100.0)
        self.assertEqual(out["metrics"]["planned_km"], 50.0)
        self.assertEqual(out["rules_version"], pr.REVIEW_RULES_VERSION)

    def test_a1_completion_boundary(self):
        self.run_km("20271205-run", 5.0)  # 35 of 50 km: exactly 70%
        self.assertEqual(self.kinds(), [])
        self.run_km("20271205-run", 4.9)  # 69.8%
        out = self.review()
        (c,) = out["changes"]
        self.assertEqual((c["rule"], c["kind"]), ("A1", "repeat_volume"))
        self.assertEqual((c["from"]["km"], c["to"]["km"]), (55.0, 50.0))
        self.assertEqual(c["evidence"], {"metric": "completion_pct", "value": 69.8, "threshold": 70})
        self.assertIn("69.8%", c["reason"])
        self.assertTrue(c["change_id"].startswith("c") and len(c["change_id"]) == 17)

    def test_open_sessions_are_not_due(self):
        self.links["20271205-run"] = None  # not settled yet: neither due nor done
        out = self.review()
        self.assertEqual(out["metrics"]["due_km"], 30.0)
        self.assertEqual(out["changes"], [])

    def test_a2_hrv_or_short_nights(self):
        self.assertEqual(
            self.kinds(health=pr.Health(flags=("hrv_down",), hrv_7d=50.0, hrv_28d=55.0)), [("A2", "early_deload")]
        )
        c = self.review(health=pr.Health(flags=("short_nights",), short_nights=3))["changes"][0]
        self.assertEqual(c["to"]["km"], 39.0)  # 0.78 x 50
        self.assertEqual(c["evidence"]["metric"], "short_nights")
        self.assertEqual(self.kinds(health=pr.Health(short_nights=2)), [])

    def test_acwr_alone_never_triggers(self):
        self.assertEqual(self.kinds(health=pr.Health(acwr=1.9)), [])
        for key in ("20271130-run", "20271203-run"):
            self.feedback[key] = pr.Feedback(6, 0, False)
        self.assertEqual(self.kinds(health=pr.Health(acwr=1.3)), [])  # not above 1.3
        c = self.review(health=pr.Health(acwr=1.31))["changes"][0]  # with easy RPE 6
        self.assertEqual((c["rule"], c["evidence"]["metric"]), ("A2", "acwr"))
        self.assertEqual(c["evidence"]["also"][0]["metric"], "easy_rpe_mean")
        self.feedback["20271203-run"] = pr.Feedback(5, 0, False)  # mean 5.5
        self.assertEqual(self.kinds(health=pr.Health(acwr=1.31)), [])

    def test_acwr_is_cited_beside_hrv(self):
        c = self.review(health=pr.Health(flags=("hrv_down",), hrv_7d=50.0, hrv_28d=56.0, acwr=1.4))["changes"][0]
        self.assertEqual(c["evidence"]["metric"], "hrv_drop_ms")
        self.assertEqual(c["evidence"]["also"], [{"metric": "acwr", "value": 1.4, "threshold": 1.3}])

    def test_a3_missed_long_run(self):
        self.links["20271205-run"] = "missed"
        kinds = self.kinds()
        self.assertIn(("A3", "long_run_km"), kinds)
        c = next(c for c in self.review()["changes"] if c["rule"] == "A3")
        self.assertEqual((c["from"]["km"], c["to"]["km"]), (22.0, 20.0))
        self.assertEqual(c["evidence"]["threshold"], 22.0)
        self.links["20271205-run"] = "replaced"
        self.assertNotIn(("A3", "long_run_km"), self.kinds())

    def test_a4_easy_rpe_two_weeks(self):
        for key in ("20271123-run", "20271126-run", "20271130-run", "20271203-run"):
            self.feedback[key] = pr.Feedback(6, 0, False)
        self.assertEqual(self.kinds(), [("A4", "cut_week"), ("A4", "easy_band")])
        band = next(c for c in self.review()["changes"] if c["kind"] == "easy_band")
        self.assertEqual(band["to"], {"slowdown": 0.03})
        cut = next(c for c in self.review()["changes"] if c["kind"] == "cut_week")
        self.assertEqual(cut["to"]["km"], 49.5)
        self.feedback["20271126-run"] = pr.Feedback(5, 0, False)  # last week 5.5
        self.assertEqual(self.kinds(), [])

    def test_a5_quality_above_target(self):
        planned = 10000 / (50 * 60)  # 3.333 m/s
        aid = self.linked["20271201-run"]
        self.feedback["20271201-run"] = pr.Feedback(5, 0, False)
        self.runs[aid] = pr.Run(pr.Km(10.0), pe.MetersPerSecond(planned * 1.02 + 1e-6))
        c = self.review()["changes"][0]
        self.assertEqual((c["rule"], c["kind"], c["edits"]), ("A5", "threshold_retest", []))
        self.assertIn("advice", c)
        self.runs[aid] = pr.Run(pr.Km(10.0), pe.MetersPerSecond(planned * 1.019))
        self.assertEqual(self.kinds(), [])
        self.runs[aid] = pr.Run(pr.Km(10.0), pe.MetersPerSecond(planned * 1.05))
        self.feedback["20271201-run"] = pr.Feedback(6, 0, False)
        self.assertEqual(self.kinds(), [])

    def test_a6_pain_or_sharp(self):
        self.feedback["20271130-run"] = pr.Feedback(4, 3, False)
        self.assertEqual(self.kinds(), [])
        self.feedback["20271130-run"] = pr.Feedback(4, 4, False)
        out = self.review()["changes"]
        self.assertEqual(sorted(c["kind"] for c in out), ["drop_quality", "hold_progression"])
        self.assertTrue(all("physiotherapist or doctor" in c["advice"] for c in out))
        self.feedback["20271130-run"] = pr.Feedback(4, 1, True)
        out = self.review()["changes"]
        self.assertEqual((out[0]["evidence"]["metric"], out[0]["evidence"]["threshold"]), ("sharp", True))

    def test_a6_always_surfaces_its_advice(self):
        """a6: next week already lighter and without quality, or no next week: an advice-only change."""
        b = body()
        for s in b["weeks"][2]["sessions"]:
            if s["role"] == "threshold":
                s["role"] = "strides"
            s["km"] = round(s["km"] * 0.7, 1)
        self.feedback["20271203-run"] = pr.Feedback(4, 8, True)
        out = pr.review_week(PID, b, W, self.today, self.links, self.linked, self.runs, self.feedback, self.health)
        (c,) = out["changes"]
        self.assertEqual((c["rule"], c["kind"], c["edits"]), ("A6", "pain_advice", []))
        self.assertIn("physiotherapist or doctor", c["advice"])
        self.assertEqual(c["evidence"]["value"], 8)
        b["weeks"] = b["weeks"][:2]  # no next week at all
        out = pr.review_week(PID, b, W, self.today, self.links, self.linked, self.runs, self.feedback, self.health)
        self.assertEqual([c["kind"] for c in out["changes"]], ["pain_advice"])

    def test_a7_after_a_missed_week(self):
        for s in body()["weeks"][1]["sessions"]:
            self.links[s["key"]] = "missed"
        for s in body()["weeks"][0]["sessions"]:
            self.run_km(s["key"], s["km"] * 0.8)  # last week: 40 km done
        c = next(c for c in self.review()["changes"] if c["rule"] == "A7")
        self.assertEqual(c["to"]["km"], 44.0)  # 1.10 x 40
        self.assertEqual(c["evidence"], {"metric": "last_done_week_km", "value": 40.0, "threshold": 1.1})
        self.links["20271130-run"] = "done"  # not a missed week
        self.assertNotIn("A7", {c["rule"] for c in self.review()["changes"]})

    def test_a8_red_day_with_quality_today(self):
        self.today = NEXT + dt.timedelta(days=2)  # 20300508-run's day
        self.assertEqual(self.kinds(health=pr.Health(today_level="yellow")), [])
        c = self.review(health=pr.Health(today_level="red"))["changes"][0]
        self.assertEqual((c["rule"], c["kind"]), ("A8", "easy_today"))
        self.today = NEXT + dt.timedelta(days=1)  # an easy day
        self.assertEqual(self.kinds(health=pr.Health(today_level="red")), [])

    def test_a8_on_a_rest_or_no_hard_cap_with_quality_today(self):
        # review rules v2: daily_status' caps rest and no_hard trigger A8 too; shorten never does
        self.today = NEXT + dt.timedelta(days=2)
        for caps, cap in ((("no_hard",), "no_hard"), (("rest",), "rest"), (("shorten", "no_hard"), "no_hard")):
            with self.subTest(caps=caps):
                out = self.review(health=pr.Health(today_level="green", today_caps=caps))
                c = out["changes"][0]
                self.assertEqual((c["rule"], c["kind"]), ("A8", "easy_today"))
                self.assertEqual(c["evidence"], {"metric": "daily_cap", "value": cap, "threshold": "no_hard"})
                self.assertIn(f"(cap {cap}: {pr.CAP_WORDS[cap]})", c["reason"])
                self.assertEqual(c["edits"], [{"op": "easy_day", "date": self.today.isoformat()}])
                self.assertEqual(out["metrics"]["today_caps"], list(caps))
        self.assertEqual(self.kinds(health=pr.Health(today_level="yellow", today_caps=("shorten",))), [])
        self.assertEqual(self.kinds(health=pr.Health(today_caps=("unknown",))), [])
        # both: the red level's evidence and reason, the cap beside it
        c = self.review(health=pr.Health(today_level="red", today_caps=("rest",)))["changes"][0]
        self.assertEqual(
            c["evidence"],
            {
                "metric": "daily_level",
                "value": "red",
                "threshold": "red",
                "also": [{"metric": "daily_cap", "value": "rest", "threshold": "no_hard"}],
            },
        )
        self.assertTrue(c["reason"].startswith("Today's daily status is red (rule level red), so today's threshold"))
        # an easy day: nothing to ease
        self.today = NEXT + dt.timedelta(days=1)
        self.assertEqual(self.kinds(health=pr.Health(today_caps=("rest",))), [])

    def test_a8_long_run_only_on_a_cap(self):
        # owner's decision Q4 (1.3.0): on a rest or no_hard day the long run is swapped too; a red level alone, or
        # a shorten cap, leaves it
        self.today = NEXT + dt.timedelta(days=6)  # next week's long run (22 km)
        self.assertEqual(self.kinds(health=pr.Health(today_level="red")), [])
        self.assertEqual(self.kinds(health=pr.Health(today_caps=("shorten",))), [])
        c = self.review(health=pr.Health(today_level="red", today_caps=("no_hard",)))["changes"][0]
        key = _k(NEXT, 6)
        self.assertEqual((c["rule"], c["kind"]), ("A8", "easy_today"))
        self.assertEqual(c["from"], {"key": key, "date": self.today.isoformat(), "role": "long"})
        # this test plan has no pace bands: the easy run keeps the long run's length
        self.assertEqual(c["to"], {"key": key, "date": self.today.isoformat(), "role": "easy", "max_km": 22.0})
        self.assertEqual(c["evidence"], {"metric": "daily_cap", "value": "no_hard", "threshold": "no_hard"})
        self.assertEqual(c["edits"], [{"op": "easy_long_day", "date": self.today.isoformat()}])
        self.assertIn("today's long run becomes an easy run of at most 22.0 km", c["reason"])
        self.assertEqual(c["change_id"], pr.change_id(PID, W, "A8", "easy_today", day=self.today))

    def test_a8_ids_name_the_day(self):
        # 1.3.0 review: an A8 id hashes its day, so a later day's swap of the same reviewed week is not hidden by an
        # approved earlier one (the store keeps an approved row as it was)
        import plan_store as ps

        store = ps.MemoryPlanStore()
        pid, _, _ = store.save_preview(store.account_fp("1"), None, dt.date(2028, 2, 25), 1, {}, body(), "e" * 64)
        cap = pr.Health(today_caps=("no_hard",))
        ids = []
        for day in (NEXT + dt.timedelta(days=2), NEXT + dt.timedelta(days=6)):  # the threshold run, the long run
            out = pr.review_week(pid, body(), W, day, self.links, self.linked, self.runs, self.feedback, cap)
            (c,) = out["changes"]
            self.assertEqual(c["change_id"], pr.change_id(pid, W, "A8", "easy_today", day=day))
            ids.append(c["change_id"])
            store.save_changes(pid, W, out["changes"])
            if len(ids) == 1:
                store.set_change_status(pid, ids, "approved")
        self.assertEqual(len(set(ids)), 2)
        self.assertNotIn(pr.change_id(pid, W, "A8", "easy_today"), ids)
        rows = {r["change_id"]: r["status"] for r in store.changes_of(pid, week_start=W)}
        self.assertEqual(rows, {ids[0]: "approved", ids[1]: "proposed"})

    def test_a8_leaves_a_session_done_today(self):
        # 1.3.0 review: a run already done or partly done today is not eased (nor are later long runs cut for it)
        cap = pr.Health(today_level="red", today_caps=("no_hard",))
        for days in (2, 6):  # the threshold run, the long run
            self.today = NEXT + dt.timedelta(days=days)
            key = _k(NEXT, days)
            for status, expect in (("done", []), ("partial_late", []), ("missed", [("A8", "easy_today")])):
                with self.subTest(days=days, status=status):
                    self.links[key] = status
                    self.assertEqual(self.kinds(health=cap), expect)
            del self.links[key]
            self.assertEqual(self.kinds(health=cap), [("A8", "easy_today")])

    def test_a8_swappable(self):
        for sport in (None, "run"):
            for role in ("threshold", "intervals", "mp", "long"):
                self.assertTrue(pr.a8_swappable(sport, role), (sport, role))
            for role in ("easy", "strides", "race", "b_race", None):
                self.assertFalse(pr.a8_swappable(sport, role), (sport, role))
        self.assertTrue(pr.a8_swappable("bike", "sweetspot"))
        self.assertTrue(pr.a8_swappable("swim", "intervals"))
        for sport, role in (("bike", "long"), ("swim", "long"), ("bike", "race"), ("tri", "threshold"), ("x", "mp")):
            self.assertFalse(pr.a8_swappable(sport, role), (sport, role))

    def test_review_rules_v2_changes_every_change_id(self):
        # the id hashes the rules version (owner's decision Q2, 1.3.0): a v1 id never matches a v2 one
        self.assertEqual(pr.REVIEW_RULES_VERSION, 2)
        self.assertEqual(
            pr.change_id(PID, W, "A8", "easy_today"),
            "c" + hashlib.sha256(f"{PID}|{W.isoformat()}|A8|easy_today|v2".encode("ascii")).hexdigest()[:16],
        )

    def test_a8_cap_reads_only_rest_and_no_hard(self):
        self.assertIsNone(pr.a8_cap(pr.Health()))
        self.assertIsNone(pr.a8_cap(pr.Health(today_caps=("shorten",))))
        self.assertEqual(pr.a8_cap(pr.Health(today_caps=("no_hard", "rest"))), "rest")  # the strictest
        self.assertEqual(pr.a8_cap(pr.Health(today_caps=("shorten", "no_hard"))), "no_hard")
        self.assertIsNone(pr.a8_cap(pr.Health(today_caps=("rest",)), {"red_level": "red"}))  # rules without caps

    def test_no_change_raises_and_no_change_for_an_ended_next_week(self):
        self.links["20271205-run"] = "missed"
        self.feedback["20271130-run"] = pr.Feedback(4, 6, True)
        for c in self.review(health=pr.Health(flags=("hrv_down",)))["changes"]:
            if "km" in (c["to"] or {}):
                self.assertLess(c["to"]["km"], c["from"]["km"])
        self.today = NEXT + dt.timedelta(days=7)
        # The next week has ended: only A6's advice, which changes no session.
        out = self.review(health=pr.Health(flags=("hrv_down",)))["changes"]
        self.assertEqual([(c["kind"], c["edits"]) for c in out], [("pain_advice", [])])

    def test_change_ids_are_stable(self):
        self.run_km("20271205-run", 1.0)
        a, b = self.review()["changes"][0], self.review()["changes"][0]
        self.assertEqual(a["change_id"], b["change_id"])
        self.assertNotEqual(a["change_id"], pr.change_id(PID, PREV, "A1", "repeat_volume"))


INPUTS = pe.PlanInputs(
    race_date=dt.date(2028, 2, 25),
    goal_time_s=3 * 3600 + 52 * 60,
    b_races=(pe.BRace(dt.date(2028, 1, 28), "tri_half"),),
)
REVIEW_DAY = dt.date(2027, 12, 5)


class Accept(unittest.TestCase):
    """Accepted changes patch the stored version (built on Sunday 2027-12-05): only the targeted sessions change."""

    @classmethod
    def setUpClass(cls):
        # without predictions (MP from the goal, easy on LT multiples): with the marathon prediction's easy band
        # a cap's long-run cut tips the week of 2028-01-03 under 80% easy and these edits are refused
        snap = dataclasses.replace(pe.sample_snapshot(REVIEW_DAY), prediction_s=())
        cls.stored = pe.plan_answer(pe.build_plan(INPUTS, snap, what_if_runs=False))

    def change(self, cid, *edits, kind="repeat_volume"):
        return {"change_id": cid, "kind": kind, "edits": list(edits)}

    def week(self, plan, start):
        return next(w for w in plan["weeks"] if w["start"] == start)

    def sessions(self, plan, pred=lambda s: True):
        return {s["key"]: s for w in plan["weeks"] for s in w["sessions"] if pred(s)}

    def assert_only(self, new, changed_dates, today):
        """Every session outside `changed_dates` is exactly the stored one (a later long run may only be
        shorter: the 2 km step); nothing up to today changed except a date listed."""
        old = self.sessions(self.stored)
        now = self.sessions(new)
        for key, s in old.items():
            if s["date"] in changed_dates:
                continue
            if s["role"] == "long" and s["date"] > today.isoformat() and key in now:
                self.assertLessEqual(now[key]["km"], s["km"])
                continue
            self.assertEqual(now.get(key), s, key)
        self.assertTrue(set(now) <= set(old))
        self.assertEqual(pr.no_raise(self.stored, new, today), [])
        self.assertEqual(set(pr.patch_problems(new, today)) - set(pr.patch_problems(self.stored, today)), set())

    def test_a_run_linked_to_a_multisport_activity_counts_no_distance(self):
        """A brick run tracked with the multisport activity of its whole brick (review 1.2.0 TW-3): its km is
        the brick's, not the run's, so done counts the planned km and partial nothing, as without a distance."""
        key = _k(W, 1)
        brick = {9: pr.Run(pr.Km(74.0), None, sport="other")}
        self.assertEqual(pr.done_km(body(), {key: "done"}, {key: 9}, brick)[key], 10.0)
        self.assertEqual(pr.done_km(body(), {key: "partial"}, {key: 9}, brick)[key], 0.0)
        run = {9: pr.Run(pr.Km(6.5), None, sport="run")}
        self.assertEqual(pr.done_km(body(), {key: "partial"}, {key: 9}, run)[key], 6.5)

    def test_inputs_round_trip(self):
        full = dataclasses.replace(
            INPUTS,
            overrides=(
                pe.Override("cap_week_km", week_start=W, km=30.0),
                pe.Override("long_run_day", week_start=W, weekday=5),
            ),
            easy_band_slowdown=0.03,
            course_id=12,
        )
        self.assertEqual(pr.inputs_from_echo(full.echo()), full)

    def test_inputs_round_trip_every_field_every_sport(self):
        """Review 1.2.0 RUN-4/TW-4: inputs_from_echo dropped tri_preset, legs_m and brick_day. EVERY sets each
        PlanInputs field off its default (a field added later fails here until it is set and read back)."""
        every = dict(
            race_date=dt.date(2028, 6, 4),
            race_distance="custom",
            goal_time_s=5 * 3600 + 30 * 60,
            b_races=(pe.BRace(dt.date(2028, 4, 2), "tri_olympic"), pe.BRace(dt.date(2028, 3, 5), "run")),
            run_days=(0, 2, 3, 5),
            rest_days=(1, 4, 6),
            long_run_day=3,
            quality_per_week=1,
            max_long_km=24.5,
            blocked_dates=(dt.date(2028, 1, 1), dt.date(2028, 2, 2)),
            overrides=(
                pe.Override("cap_km", key="20280105-run", km=8.0, sport="run"),
                pe.Override("cap_week_km", week_start=dt.date(2028, 1, 3), minutes=300.0, sport="bike"),
                pe.Override("cap_long", date=dt.date(2028, 1, 9), m=2000.0, sport="swim"),
                pe.Override("long_run_day", week_start=dt.date(2028, 1, 10), weekday=0),
                pe.Override("swap", date=dt.date(2028, 1, 11), date_b=dt.date(2028, 1, 12)),
            ),
            long_share=0.45,
            course_id=77,
            easy_band_slowdown=0.03,
            sport="tri",
            distance_m=51500.0,
            plan_sports=("swim", "bike", "run"),
            bike_days=(0, 2, 5),
            long_ride_day=5,
            bike_quality=1,
            max_long_ride_min=240.0,
            swim_days=(0, 3),
            long_swim_day=3,
            swim_quality=1,
            max_long_swim_m=3000.0,
            swim_threshold_s=105.0,
            pool_length_m=22.86,
            tri_preset="70.3",
            legs_m=(1500.0, 40000.0, 10000.0),
            brick_day=5,
            quality_given=("run", "swim"),
            long_swim_day_given=True,
        )
        default = pe.PlanInputs(race_date=dt.date(2000, 1, 1))
        # 1.2.2: a fitness plan's own fields stand in for the race fields (its echo has none), so they have their
        # own case below instead of a place in EVERY
        fitness_only = ("goal", "target_hours", "sport_hours")
        for f in dataclasses.fields(pe.PlanInputs):
            if f.name in fitness_only:
                continue
            self.assertIn(f.name, every, f"EVERY lacks the PlanInputs field {f.name}")
            self.assertNotEqual(every[f.name], getattr(default, f.name), f.name)
        cases = {
            "every": pe.PlanInputs(**every),
            "run custom": pe.PlanInputs(race_date=dt.date(2028, 6, 4), race_distance="custom", distance_m=15000.0),
            "bike": pe.PlanInputs(
                race_date=dt.date(2028, 6, 4),
                sport="bike",
                race_distance="custom",
                distance_m=90000.0,
                plan_sports=("bike",),
                long_ride_day=0,
                bike_quality=0,
            ),
            "swim": pe.PlanInputs(
                race_date=dt.date(2028, 6, 4),
                sport="swim",
                race_distance="custom",
                distance_m=3800.0,
                swim_days=(),
                long_swim_day=0,
                swim_quality=0,
            ),
            "tri preset": pe.PlanInputs(race_date=dt.date(2028, 6, 4), sport="tri", tri_preset="olympic", brick_day=0),
            "tri legs": pe.PlanInputs(
                race_date=dt.date(2028, 6, 4), sport="tri", legs_m=(1900.0, 90000.0, 21100.0), brick_day=6
            ),
            "run+bike": pe.PlanInputs(race_date=dt.date(2028, 6, 4), plan_sports=("run", "bike"), bike_days=(1, 3)),
            # F6 (verifier of final6): a long_swim_day of Sunday the athlete gave is listed and read back as given
            "swim, a given sun": pe.PlanInputs(
                race_date=dt.date(2028, 6, 4),
                sport="swim",
                race_distance="custom",
                distance_m=1500.0,
                long_swim_day=6,
                long_swim_day_given=True,
            ),
            "fitness": tpf.make_inputs(
                dt.date(2028, 6, 4),
                ("run", "bike", "swim"),
                sport_hours=(("swim", 1.5), ("bike", 4.0), ("run", 2.5)),
                bike_days=(0, 2, 5),
                swim_days=(0, 3),
                quality_per_week=1,
                quality_given=("run",),
                blocked_dates=(dt.date(2028, 2, 2),),
            ),
            "fitness, rides alone": tpf.make_inputs(dt.date(2028, 6, 4), ("bike",), 5.0, bike_quality=0),
        }
        for f in fitness_only:
            self.assertNotEqual(getattr(cases["fitness"], f), getattr(default, f), f)
        for name, inputs in cases.items():
            with self.subTest(name):
                stored = json.loads(json.dumps(inputs.echo()))
                self.assertEqual(pr.inputs_from_echo(stored), inputs)
                self.assertEqual(pr.inputs_from_echo(stored).echo(), inputs.echo())
        import plan_tools as pt  # the review's repro: the stored triathlon inputs check again

        for kw in (
            dict(tri_preset="olympic", brick_day="sat"),
            dict(legs="1.9,90,21.1", brick_day="sat"),
            dict(tri_preset="70.3", quality_per_week=2, swim_quality="2"),
        ):  # F5: quality_given
            with self.subTest(**kw):
                inputs = pt.plan_inputs(dt.date(2026, 11, 29), race_date="2027-06-14", sport="tri", **kw)
                stored = pr.inputs_from_echo(json.loads(json.dumps(inputs.echo())))
                self.assertEqual(stored, inputs)
                pe.check_inputs(stored)

    def test_a_cap_on_monday_wednesday_and_saturday_keeps_the_rest_of_the_week(self):
        start = "2027-12-06"
        stored_week = self.week(self.stored, start)
        for today in (dt.date(2027, 12, 6), dt.date(2027, 12, 8), dt.date(2027, 12, 11)):
            with self.subTest(today=today):
                limit = stored_week["planned_km"] - 6
                new, accepted, refused, applied = pr.apply_changes(
                    self.stored,
                    [self.change("c" + "1" * 16, {"op": "cap_week", "week_start": start, "km": limit})],
                    today,
                )
                cut = [s["date"] for s in stored_week["sessions"] if s["date"] > today.isoformat()]
                self.assertEqual(refused, [])
                self.assert_only(new, set(cut), today)
                week = self.week(new, start)
                # The runs up to today count as planned (no done km given); only later ones were cut.
                if applied:
                    self.assertLessEqual(
                        week["planned_km"],
                        max(limit, sum(s["km"] for s in stored_week["sessions"] if s["date"] <= today.isoformat()))
                        + 0.05,
                    )
                    self.assertNotEqual(new["content_hash"], self.stored["content_hash"])
                for s in stored_week["sessions"]:
                    if s["date"] <= today.isoformat():
                        self.assertIn(s, week["sessions"])

    def test_done_km_count_in_the_current_week(self):
        start, today = "2027-12-06", dt.date(2027, 12, 8)
        stored_week = self.week(self.stored, start)
        past = [s for s in stored_week["sessions"] if s["date"] < today.isoformat()]
        self.assertTrue(past)
        limit = stored_week["planned_km"] - 2
        edit = {"op": "cap_week", "week_start": start, "km": limit}
        as_planned, _, _, _ = pr.apply_changes(self.stored, [self.change("c" + "1" * 16, edit)], today)
        nothing_run, _, _, _ = pr.apply_changes(self.stored, [self.change("c" + "1" * 16, edit)], today, done={})
        # With the past runs not run, less has to be cut from the rest of the week.
        self.assertGreaterEqual(self.week(nothing_run, start)["planned_km"], self.week(as_planned, start)["planned_km"])

    def test_held_deload_and_dropped_quality_cut_the_next_week(self):
        """wk0: the stored plan's week of 2027-12-13 is cut to 78% and its quality made easy, applied on its
        Monday or its Wednesday."""
        nxt = "2027-12-13"
        week = self.week(self.stored, nxt)
        quality = [s for s in week["sessions"] if s["role"] in pe.QUALITY_ROLES]
        for today in (dt.date(2027, 12, 13), dt.date(2027, 12, 15)):
            with self.subTest(today=today):
                changes = [
                    self.change(
                        "c" + "1" * 16,
                        {"op": "cap_week", "week_start": nxt, "km": round(week["planned_km"] * 0.78, 1)},
                        kind="early_deload",
                    ),
                    self.change("c" + "2" * 16, {"op": "easy_quality", "week_start": nxt}, kind="drop_quality"),
                ]
                new, accepted, refused, applied = pr.apply_changes(self.stored, changes, today)
                self.assertEqual(refused, [])
                new_week = self.week(new, nxt)
                self.assertLess(new_week["planned_km"], week["planned_km"])
                later_quality = [
                    s for s in new_week["sessions"] if s["role"] in pe.QUALITY_ROLES and s["date"] > today.isoformat()
                ]
                self.assertEqual(later_quality, [])
                self.assertIn("c" + "1" * 16, applied)
                if any(s["date"] > today.isoformat() for s in quality):
                    self.assertIn("c" + "2" * 16, applied)

    def test_a8_eases_only_todays_quality(self):
        q = next(s for w in self.stored["weeks"] for s in w["sessions"] if s["role"] in pe.QUALITY_ROLES)
        today = dt.date.fromisoformat(q["date"])
        new, accepted, refused, applied = pr.apply_changes(
            self.stored, [self.change("c" + "3" * 16, {"op": "easy_day", "date": q["date"]}, kind="easy_today")], today
        )
        self.assertEqual(applied, ["c" + "3" * 16])
        same = self.sessions(new)[q["key"]]
        self.assertEqual((same["role"], same["km"], same["date"]), ("easy", q["km"], q["date"]))
        self.assert_only(new, {q["date"]}, today - dt.timedelta(days=1))

    def test_a8_long_run_becomes_an_easy_run_under_the_easy_cap(self):
        # review rules v2: the long run today becomes an easy run of at most easy_max_min at the easy band's middle
        long = next(
            s
            for w in self.stored["weeks"]
            for s in w["sessions"]
            if s["role"] == "long" and s["km"] >= 16 and w["kind"] == "normal"
        )
        today = dt.date.fromisoformat(long["date"])
        mid = sum(pr._bands(self.stored)["easy"]) / 2
        cap_km = int(mid * pe.RULES["easy_max_min"] * 60 / 100) / 10
        self.assertLess(cap_km, long["km"])
        self.assertEqual(pr._easy_long_m(self.stored, long["km"]), cap_km * 1000)
        edit = {"op": "easy_long_day", "date": long["date"]}
        new, accepted, refused, applied = pr.apply_changes(
            self.stored, [self.change("c" + "5" * 16, edit, kind="easy_today")], today
        )
        self.assertEqual((applied, refused), (["c" + "5" * 16], []))
        same = self.sessions(new)[long["key"]]
        self.assertEqual((same["role"], same["km"], same["date"]), ("easy", cap_km, long["date"]))
        self.assertLessEqual(same["km"] * 1000 / mid, pe.RULES["easy_max_min"] * 60 + 1e-6)
        # only today's run changes, and a later long run at most gets shorter (the step from the last long run)
        self.assert_only(new, {long["date"]}, today - dt.timedelta(days=1))
        # a past day is refused, a day without a long run changes nothing
        _n, _a, refused, applied = pr.apply_changes(
            self.stored, [self.change("c" + "5" * 16, edit, kind="easy_today")], today + dt.timedelta(days=1)
        )
        self.assertEqual((applied, [r["rule"] for r in refused]), ([], ["past_day"]))
        other = {"op": "easy_long_day", "date": (today - dt.timedelta(days=1)).isoformat()}
        _n, accepted, _r, applied = pr.apply_changes(
            self.stored, [self.change("c" + "5" * 16, other, kind="easy_today")], today - dt.timedelta(days=1)
        )
        self.assertEqual((accepted, applied), (["c" + "5" * 16], []))

    def test_the_easy_band_slows_only_later_easy_and_long_runs(self):
        today = dt.date(2027, 12, 8)
        new, _acc, _ref, applied = pr.apply_changes(
            self.stored, [self.change("c" + "4" * 16, {"op": "easy_band", "slowdown": 0.03}, kind="easy_band")], today
        )
        self.assertEqual(applied, ["c" + "4" * 16])
        self.assertEqual(new["inputs"]["easy_band_slowdown"], 0.03)
        old, now = self.sessions(self.stored), self.sessions(new)
        for key, s in old.items():
            if s["date"] <= today.isoformat() or s["role"] not in ("easy", "long", "strides"):
                self.assertEqual(now[key], s)
            elif s["role"] == "long":
                # the km stay unless the long run no longer fits 3 h at the slower band's slow edge: then it fits
                edge = now[key]["steps"][0]["speed_mps"][0]
                pace = max(1000 / edge, round(1000 / edge))
                self.assertLessEqual(now[key]["km"] * pace, 10800 + 1e-6)
                self.assertEqual(now[key]["km"], s["km"] if s["km"] * pace <= 10800 else int(10800 / pace * 10) / 10)
                self.assertLess(now[key]["steps"][0]["speed_mps"][1], s["steps"][0]["speed_mps"][1])
            else:
                # strides: the jog between them is shorter at the slower easy pace
                self.assertLessEqual(now[key]["km"], s["km"])
                self.assertGreaterEqual(now[key]["km"], round(s["km"] - (0.1 if s["role"] == "strides" else 0), 1))
                self.assertLess(now[key]["steps"][0]["speed_mps"][1], s["steps"][0]["speed_mps"][1])
        self.assertEqual(pr.no_raise(self.stored, new, today), [])

    def test_a_slower_easy_run_stays_under_the_easy_cap(self):
        # The daily report calls a run of 75 minutes or more long: a slower band must not make an easy run long.
        today = dt.date(2027, 12, 8)
        stored = copy.deepcopy(self.stored)
        later = [
            s for w in stored["weeks"] for s in w["sessions"] if s["role"] == "easy" and s["date"] > today.isoformat()
        ]
        later[0]["km"] = 14.0
        new, _acc, _ref, applied = pr.apply_changes(
            stored, [self.change("c" + "4" * 16, {"op": "easy_band", "slowdown": 0.05}, kind="easy_band")], today
        )
        self.assertEqual(applied, ["c" + "4" * 16])
        for s in self.sessions(new).values():
            if s["role"] == "easy" and s["date"] > today.isoformat():
                mid = sum(s["steps"][0]["speed_mps"]) / 2
                self.assertLessEqual(s["km"] * 1000 / mid, pe.RULES["easy_max_min"] * 60 + 1e-6, s)
        self.assertLess(self.sessions(new)[later[0]["key"]]["km"], 14.0)
        self.assertEqual(pr.no_raise(stored, new, today), [])

    def test_a_slower_band_keeps_the_long_run_within_its_time_cap(self):
        # 1.2.0 app test: A4 kept the long run's km, so at the slower band's slow edge it could run over long_max_s
        # (3 h for a marathon): a long run that fit 3 h at the stored band is shortened to fit at the slower one
        today = dt.date(2027, 12, 8)
        stored = copy.deepcopy(self.stored)
        later = [
            s for w in stored["weeks"] for s in w["sessions"] if s["role"] == "long" and s["date"] > today.isoformat()
        ]
        slow = pr._bands(stored)["long"][0]
        later[0]["km"] = int(10800 * slow / 100) / 10  # 3 h at the stored slow edge, 100 m down
        new, _acc, _ref, applied = pr.apply_changes(
            stored, [self.change("c" + "4" * 16, {"op": "easy_band", "slowdown": 0.05}, kind="easy_band")], today
        )
        self.assertEqual(applied, ["c" + "4" * 16])
        for s in self.sessions(new).values():
            if s["role"] == "long" and s["date"] > today.isoformat():
                edge = s["steps"][0]["speed_mps"][0]
                self.assertLessEqual(s["km"] * max(1000 / edge, round(1000 / edge)), 10800 + 1e-6, s)
        self.assertLess(self.sessions(new)[later[0]["key"]]["km"], later[0]["km"])
        self.assertEqual(pr.no_raise(stored, new, today), [])

    def test_a_shorter_long_run_keeps_the_step_and_too_short_is_refused(self):
        today = dt.date(2027, 12, 6)
        week = self.week(self.stored, "2027-12-06")
        long = next(s for s in week["sessions"] if s["role"] == "long")
        new, _acc, refused, applied = pr.apply_changes(
            self.stored,
            [self.change("c" + "5" * 16, {"op": "cap_long", "week_start": "2027-12-06", "km": long["km"] - 3})],
            today,
        )
        self.assertEqual((refused, applied), ([], ["c" + "5" * 16]))
        self.assertLessEqual(self.sessions(new)[long["key"]]["km"], long["km"] - 3 + 0.05)
        self.assertEqual(set(pr.patch_problems(new, today)) - set(pr.patch_problems(self.stored, today)), set())
        _new, _acc, refused, applied = pr.apply_changes(
            self.stored, [self.change("c" + "6" * 16, {"op": "cap_long", "week_start": "2027-12-06", "km": 2.0})], today
        )
        self.assertEqual((refused[0]["rule"], applied), ("easy_min_km", []))

    def test_a_refused_lower_cap_falls_back_to_the_next(self):
        """caps: a cap so low it breaks the easy share is refused; the other cap of the week still applies,
        in either order."""
        week = next(
            w
            for w in self.stored["weeks"]
            if w["kind"] == "normal" and any(s["role"] in pe.QUALITY_ROLES for s in w["sessions"])
        )
        start = week["start"]
        today = dt.date.fromisoformat(start) - dt.timedelta(days=1)
        quality = next(s for s in week["sessions"] if s["role"] in pe.QUALITY_ROLES)
        low = self.change("c" + "a" * 16, {"op": "cap_week", "week_start": start, "km": quality["km"] + 1})
        high = self.change("c" + "b" * 16, {"op": "cap_week", "week_start": start, "km": week["planned_km"] - 4})
        for order in ([low, high], [high, low]):
            new, accepted, refused, applied = pr.apply_changes(self.stored, order, today)
            self.assertEqual([r["change_id"] for r in refused], ["c" + "a" * 16])
            self.assertEqual(applied, ["c" + "b" * 16])
            self.assertLessEqual(self.week(new, start)["planned_km"], week["planned_km"] - 4 + 0.05)

    def test_past_week_refused_cap_above_held_and_advice_accepted_without_a_patch(self):
        today = REVIEW_DAY
        past = self.change("c" + "6" * 16, {"op": "cap_week", "week_start": "2027-11-22", "km": 10})
        high = self.change("c" + "7" * 16, {"op": "cap_week", "week_start": "2027-12-06", "km": 500})
        advice = self.change("c" + "8" * 16, kind="pain_advice")
        new, accepted, refused, applied = pr.apply_changes(self.stored, [past, high, advice], today)
        self.assertEqual(accepted, ["c" + "7" * 16, "c" + "8" * 16])
        self.assertEqual(applied, [])
        self.assertEqual(refused[0]["rule"], "past_week")
        self.assertEqual(new["content_hash"], self.stored["content_hash"])
        self.assertEqual(new["weeks"], self.stored["weeks"])

    def test_bad_and_unknown_edits_are_refused(self):
        bad = [
            self.change("c" + "1" * 16, {"op": "raise_week", "week_start": "2027-12-06"}),
            self.change("c" + "2" * 16, {"op": "cap_week", "week_start": "2027-12-06"}),
            self.change("c" + "3" * 16, {"op": "easy_day", "date": "2027-11-30"}),
        ]
        _new, accepted, refused, applied = pr.apply_changes(self.stored, bad, REVIEW_DAY)
        self.assertEqual([r["rule"] for r in refused], ["unknown_edit", "bad_edit", "past_day"])
        self.assertEqual((accepted, applied), ([], []))


def _long_steps(base, after, km):
    """cap_km edits that keep a shorter long run on `after` within the plan's 2 km long-run step: each later long
    run of a normal week at most the shortened one plus one step per such long run since (only where the plan has
    more). [(date, km)]."""
    step = float(pe.RULES["long_step_m"]) / 1000.0
    out = []
    limit = km
    for w in base["weeks"]:
        if w.get("kind") != "normal":
            continue
        for s in w["sessions"]:
            if s.get("role") != "long" or s.get("sport", "run") != "run" or s["date"] <= after:
                continue
            limit = round(limit + step, 1)
            if s["km"] <= limit + 0.05:
                return out
            out.append((s["date"], limit))
    return out


class EngineOverrides(unittest.TestCase):
    """The additive engine overrides Stage 4 uses: cap_km and easy by date."""

    def test_cap_km_only_shortens(self):
        snap = pe.sample_snapshot()
        base = pe.build_plan(INPUTS, snap, what_if_runs=False)
        long = next(s for w in base["weeks"] for s in w["sessions"] if s["role"] == "long")
        day = dt.date.fromisoformat(long["date"])
        up = pe.build_plan(
            dataclasses.replace(INPUTS, overrides=(pe.Override("cap_km", date=day, km=long["km"] + 3),)),
            snap,
            what_if_runs=False,
        )
        self.assertEqual(up["overrides"]["refused"][0]["rule"], "raises_load")
        steps = tuple(
            pe.Override("cap_km", date=dt.date.fromisoformat(d), km=k)
            for d, k in reversed(_long_steps(base, long["date"], long["km"] - 2))
        )
        self.assertTrue(steps and all(o.kind == "cap_km" for o in steps))
        down = pe.build_plan(
            dataclasses.replace(INPUTS, overrides=steps + (pe.Override("cap_km", key=long["key"], km=long["km"] - 2),)),
            snap,
            what_if_runs=False,
        )
        self.assertEqual(down["overrides"]["refused"], [])
        q = next(s for w in base["weeks"] for s in w["sessions"] if s["role"] in pe.QUALITY_ROLES)
        bad = pe.build_plan(
            dataclasses.replace(INPUTS, overrides=(pe.Override("cap_km", key=q["key"], km=3.0),)),
            snap,
            what_if_runs=False,
        )
        self.assertEqual(bad["overrides"]["refused"][0]["rule"], "cap_km_role")

    def test_slowdown_out_of_range(self):
        with self.assertRaises(pe.PlanError):
            pe.check_inputs(dataclasses.replace(INPUTS, easy_band_slowdown=0.2))
        self.assertNotIn("easy_band_slowdown", INPUTS.echo())


class RemadeNotes(unittest.TestCase):
    """Rule 7's fixed notes survive a patched session: the first run's as it is, the first long run's with its
    new km; another role drops the long-run note."""

    def test_notes(self):
        paces = pe.Paces(pe.MetersPerSecond(3.55), None, pe.RULES)
        sore = {"key": "20280201-run", "date": "2028-02-01", "note": pe.NOTE_SORE}
        self.assertEqual(pr._remake(sore, "easy", 4000.0, paces)["note"], pe.NOTE_SORE)
        first = {"key": "20280204-run", "date": "2028-02-04", "note": pe.first_long_note(15200.0)}
        out = pr._remake(first, "long", 12000.0, paces)
        self.assertEqual(out["note"], pe.first_long_note(12000.0))
        self.assertIn("Run up to 12.0 km", out["note"])
        self.assertIn("otherwise run 8-9 km easy", out["note"])
        self.assertNotIn("note", pr._remake(first, "easy", 12000.0, paces))


if __name__ == "__main__":
    unittest.main()
