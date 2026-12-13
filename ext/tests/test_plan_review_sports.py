"""plan_review v4 step E: the weekly review rules A1-A8 for rides (minutes) and swims (metres), a plan with more
than one sport, and accepted changes patching the stored bike and swim goldens (g9-g12). Standard library only."""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import hashlib
import json
import os
import unittest

import plan_engine as pe
import plan_review as pr

PID = "b" * 32
W = dt.date(2027, 11, 29)  # the reviewed week
PREV = W - dt.timedelta(days=7)
NEXT = W + dt.timedelta(days=7)
TODAY = NEXT  # the Monday after the reviewed week
FTP = 250
GOLDEN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "plan")


def _ride(day, role, minutes):
    pct = {"easy": [56, 75], "long": [56, 75], "sweetspot": [88, 94]}[role]
    return {
        "key": pe.session_key(day, "bike"),
        "date": day.isoformat(),
        "role": role,
        "km": None,
        "minutes": minutes,
        "sport": "bike",
        "hard_or_long": role != "easy",
        "steps": [{"type": "interval", "time_s": minutes * 60, "power_pct": pct}],
    }


def _swim(day, role, meters, minutes):
    if role == "threshold":
        steps = [
            {
                "type": "repeat",
                "times": 10,
                "steps": [
                    {"type": "interval", "distance_m": meters / 10, "speed_mps": [0.87, 0.91]},
                    {"type": "rest", "time_s": 15},
                ],
            }
        ]
    else:
        steps = [{"type": "interval", "distance_m": meters}]
    return {
        "key": pe.session_key(day, "swim"),
        "date": day.isoformat(),
        "role": role,
        "km": round(meters / 1000, 1),
        "m": meters,
        "minutes": minutes,
        "sport": "swim",
        "hard_or_long": role not in ("easy", "technique"),
        "steps": steps,
    }


def _week(n, start, sport, scale=1.0):
    d = [start + dt.timedelta(days=k) for k in (1, 2, 4, 6)]
    if sport == "bike":
        sessions = [
            _ride(d[0], "easy", round(60 * scale)),
            _ride(d[1], "sweetspot", 70),
            _ride(d[2], "easy", round(60 * scale)),
            _ride(d[3], "long", round(150 * scale)),
        ]
    else:
        sessions = [
            _swim(d[0], "easy", round(2000 * scale), 45),
            _swim(d[1], "threshold", 2000, 40),
            _swim(d[2], "easy", round(2000 * scale), 45),
            _swim(d[3], "long", round(3000 * scale), 65),
        ]
    return {
        "week": n,
        "start": start.isoformat(),
        "end": (start + dt.timedelta(days=6)).isoformat(),
        "kind": "normal",
        "sessions": sessions,
    }


def body(sport):
    return {
        "weeks": [_week(1, PREV, sport), _week(2, W, sport), _week(3, NEXT, sport, 1.1)],
        "inputs": {},
        "start": {"ftp_w": FTP, "targets": "power"} if sport == "bike" else {},
    }


class SportReview(unittest.TestCase):
    """Every ride or swim of both weeks done at its planned volume, RPE 4, no pain, neutral health: no change."""

    SPORT = "bike"
    UNIT = "min"
    FIELD = "minutes"

    def setUp(self):
        self.body = body(self.SPORT)
        self.links, self.linked, self.acts, self.feedback = {}, {}, {}, {}
        aid = 500
        for w in self.body["weeks"][:2]:
            for s in w["sessions"]:
                aid += 1
                self.links[s["key"]] = "done"
                self.linked[s["key"]] = aid
                self.acts[aid] = self.act(pr.amount_of(s, self.SPORT))
                self.feedback[s["key"]] = pr.Feedback(4, 0, False)
        self.health = pr.Health()
        self.today = TODAY

    def act(self, amount, **kw):
        if self.SPORT == "bike":
            return pr.Run(pr.Km(amount * 0.45), pe.MetersPerSecond(7.5), sport="bike", minutes=float(amount), **kw)
        return pr.Run(
            pr.Km(round(amount / 1000.0, 3)),
            pe.MetersPerSecond(0.8),
            sport="swim",
            minutes=round(amount / 50.0, 1),
            **kw,
        )

    def key(self, week, i):
        return self.body["weeks"][week]["sessions"][i]["key"]

    def set_amount(self, key, amount):
        self.acts[self.linked[key]] = self.act(amount)

    def review(self, **kw):
        return pr.review_plan(
            PID,
            kw.get("body", self.body),
            W,
            self.today,
            self.links,
            self.linked,
            self.acts,
            self.feedback,
            kw.get("health", self.health),
        )

    def kinds(self, **kw):
        return sorted((c["rule"], c["kind"]) for c in self.review(**kw)["changes"])

    def change(self, rule, **kw):
        return next(c for c in self.review(**kw)["changes"] if c["rule"] == rule)

    def test_quiet_week_has_no_change(self):
        out = self.review()
        self.assertEqual(out["changes"], [])
        self.assertEqual(out["sports"], [self.SPORT])
        m = out["metrics"]["by_sport"][self.SPORT]
        self.assertEqual((m["unit"], m["completion_pct"]), (self.UNIT, 100.0))
        self.assertNotIn("planned_km", m)

    def test_a1_completion_boundary(self):
        long = self.key(1, 3)
        planned = sum(pr.amount_of(s, self.SPORT) for s in self.body["weeks"][1]["sessions"])
        self.set_amount(long, pr.amount_of(self.body["weeks"][1]["sessions"][3], self.SPORT) - 0.3 * planned)
        self.assertEqual(self.kinds(), [])  # exactly 70%
        self.set_amount(long, pr.amount_of(self.body["weeks"][1]["sessions"][3], self.SPORT) - 0.32 * planned)
        c = self.change("A1")
        self.assertEqual((c["kind"], c["sport"]), ("repeat_volume", self.SPORT))
        self.assertEqual(c["to"][self.FIELD], planned)
        self.assertGreater(c["from"][self.FIELD], planned)
        self.assertEqual(c["evidence"], {"metric": "completion_pct", "value": 68.0, "threshold": 70})
        self.assertEqual(
            c["edits"], [{"op": "cap_week", "sport": self.SPORT, "week_start": NEXT.isoformat(), "amount": planned}]
        )
        self.assertIn(f" {self.UNIT}", c["reason"])

    def test_an_activity_of_another_sport_counts_as_planned_only(self):
        long = self.key(1, 3)
        self.acts[self.linked[long]] = pr.Run(pr.Km(1.0), pe.MetersPerSecond(3.0), sport="run", minutes=5.0)
        self.assertEqual(self.kinds(), [])  # done: the planned volume, not the run's
        self.links[long] = "partial"
        self.assertIn(("A1", "repeat_volume"), self.kinds())  # partial without its sport's volume: nothing

    def test_a2_hrv_deloads_in_the_unit(self):
        planned = sum(pr.amount_of(s, self.SPORT) for s in self.body["weeks"][1]["sessions"])
        c = self.change("A2", health=pr.Health(flags=("hrv_down",), hrv_7d=50.0, hrv_28d=56.0, acwr=1.4))
        self.assertEqual(c["to"][self.FIELD], float(round(planned * 0.78)))
        self.assertEqual(c["evidence"]["also"], [{"metric": "acwr", "value": 1.4, "threshold": 1.3}])
        self.assertEqual(self.kinds(health=pr.Health(acwr=1.9)), [])  # ACWR alone never

    def test_a3_missed_long_session(self):
        self.links[self.key(1, 3)] = "missed"
        c = self.change("A3")
        kind = {"bike": "long_ride_min", "swim": "long_swim_m"}[self.SPORT]
        long_now = pr.amount_of(self.body["weeks"][1]["sessions"][3], self.SPORT)
        self.assertEqual((c["kind"], c["to"][self.FIELD]), (kind, long_now))
        self.assertEqual(
            c["edits"][0], {"op": "cap_long", "sport": self.SPORT, "week_start": NEXT.isoformat(), "amount": long_now}
        )

    def test_a4_cuts_the_week_without_a_band(self):
        for w in (0, 1):
            for i in (0, 2):
                self.feedback[self.key(w, i)] = pr.Feedback(6, 0, False)
        self.assertEqual(self.kinds(), [("A4", "cut_week")])
        c = self.change("A4")
        self.assertEqual(
            c["edits"], [{"op": "cut_week", "sport": self.SPORT, "week_start": NEXT.isoformat(), "share": 0.1}]
        )
        self.assertEqual(c["to"][self.FIELD], float(round(c["from"][self.FIELD] * 0.9)))

    def test_a5_quality_above_plan(self):
        q = self.key(1, 1)
        self.feedback[q] = pr.Feedback(5, 0, False)
        if self.SPORT == "bike":
            planned_w = FTP * 0.91
            self.acts[self.linked[q]] = self.act(70, power_w=planned_w * 1.03)
            metric = "quality_power_vs_plan"
        else:
            planned = 2000 / (40 * 60 - 150)
            self.acts[self.linked[q]] = self.act(2000, moving_s=2000 / (planned * 1.03))
            metric = "quality_speed_vs_plan"
        c = self.change("A5")
        self.assertEqual((c["kind"], c["edits"], c["evidence"]["metric"]), ("threshold_retest", [], metric))
        self.assertIn("FTP" if self.SPORT == "bike" else "threshold swim test", c["advice"])
        self.feedback[q] = pr.Feedback(6, 0, False)
        self.assertEqual(self.kinds(), [])

    def test_a6_pain_holds_and_eases_this_sport(self):
        self.feedback[self.key(1, 0)] = pr.Feedback(4, 5, False)
        out = self.review()["changes"]
        self.assertEqual(sorted(c["kind"] for c in out), ["drop_quality", "hold_progression"])
        self.assertTrue(all("physiotherapist or doctor" in c["advice"] for c in out))
        drop = next(c for c in out if c["kind"] == "drop_quality")
        self.assertEqual(drop["edits"], [{"op": "easy_quality", "sport": self.SPORT, "week_start": NEXT.isoformat()}])

    def test_a7_after_a_missed_week(self):
        for s in self.body["weeks"][1]["sessions"]:
            self.links[s["key"]] = "missed"
        done = 0.0
        for s in self.body["weeks"][0]["sessions"]:
            amount = round(pr.amount_of(s, self.SPORT) * 0.5)
            self.set_amount(s["key"], amount)
            done += amount
        c = self.change("A7")
        self.assertEqual(c["to"][self.FIELD], float(round(done * 1.1)))
        self.assertEqual(c["evidence"]["value"], done)

    def test_a8_red_day_with_quality_today(self):
        self.today = NEXT + dt.timedelta(days=2)
        self.assertEqual(self.kinds(health=pr.Health(today_level="yellow")), [])
        c = self.change("A8", health=pr.Health(today_level="red"))
        self.assertEqual(c["edits"], [{"op": "easy_day", "sport": self.SPORT, "date": self.today.isoformat()}])
        self.assertTrue(pr.quality_today(self.body, self.today))
        self.assertFalse(pr.quality_today(self.body, self.today + dt.timedelta(days=1)))

    def test_a8_on_a_no_hard_cap_eases_a_quality_session_but_no_long_one(self):
        # review rules v2: a rest or no_hard cap eases today's quality ride or swim; the long session swap is the
        # long run's only (owner's decision Q4)
        self.today = NEXT + dt.timedelta(days=2)
        self.assertEqual(self.kinds(health=pr.Health(today_caps=("shorten",))), [])
        c = self.change("A8", health=pr.Health(today_level="green", today_caps=("no_hard",)))
        self.assertEqual(c["evidence"], {"metric": "daily_cap", "value": "no_hard", "threshold": "no_hard"})
        self.assertEqual(c["edits"], [{"op": "easy_day", "sport": self.SPORT, "date": self.today.isoformat()}])
        long_day = next(
            dt.date.fromisoformat(s["date"])
            for w in self.body["weeks"]
            for s in w["sessions"]
            if s["role"] == "long" and s["date"] >= NEXT.isoformat()
        )
        self.today = long_day
        self.assertEqual(self.kinds(health=pr.Health(today_caps=("rest",))), [])
        self.assertTrue(pr.a8_today(self.body, NEXT + dt.timedelta(days=2)))
        self.assertFalse(pr.a8_today(self.body, long_day))  # no long run in a ride or swim plan

    def test_a8_leaves_a_session_done_today(self):
        # 1.3.0 review: a quality ride or swim already done or partly done today is not eased
        self.today = NEXT + dt.timedelta(days=2)
        cap = pr.Health(today_caps=("no_hard",))
        c = self.change("A8", health=cap)
        self.assertEqual(c["change_id"], pr.change_id(PID, W, "A8", "easy_today", self.SPORT, self.today))
        key = c["from"]["key"]
        for status in ("done", "partial"):
            self.links[key] = status
            self.assertEqual(self.kinds(health=cap), [])

    def test_change_ids_name_the_sport(self):
        self.links[self.key(1, 3)] = "missed"
        a = self.change("A1")
        self.assertEqual(a["change_id"], self.change("A1")["change_id"])
        self.assertEqual(a["change_id"], pr.change_id(PID, W, "A1", "repeat_volume", self.SPORT))
        self.assertNotEqual(a["change_id"], pr.change_id(PID, W, "A1", "repeat_volume"))

    def test_no_change_raises(self):
        self.links[self.key(1, 3)] = "missed"
        self.feedback[self.key(1, 0)] = pr.Feedback(6, 6, True)
        for c in self.review(health=pr.Health(flags=("hrv_down",)))["changes"]:
            if self.FIELD in (c["to"] or {}):
                self.assertLess(c["to"][self.FIELD], c["from"][self.FIELD])


class SwimReview(SportReview):
    SPORT = "swim"
    UNIT = "m"
    FIELD = "m"


class Mixed(unittest.TestCase):
    """A plan with runs and rides: each sport reviewed in its unit, each change labelled; a run-only plan gets
    review_week's answer unchanged."""

    def test_run_only_is_review_week(self):
        import test_plan_review as tpr

        case = tpr.Review("test_quiet_week_has_no_change")
        case.setUp()
        case.run_km("20271205-run", 1.0)
        b = tpr.body()
        args = (PID, b, tpr.W, case.today, case.links, case.linked, case.runs, case.feedback, case.health)
        self.assertEqual(pr.review_plan(*args), pr.review_week(*args))
        self.assertNotIn("sports", pr.review_plan(*args))

    def test_runs_and_rides(self):
        import test_plan_review as tpr

        run_case = tpr.Review("test_quiet_week_has_no_change")
        run_case.setUp()
        ride_case = SportReview("test_quiet_week_has_no_change")
        ride_case.setUp()
        b = tpr.body()
        for w, rides in zip(b["weeks"], ride_case.body["weeks"]):
            w["sessions"] = w["sessions"] + rides["sessions"]
        b["start"] = ride_case.body["start"]
        links = {**run_case.links, **ride_case.links}
        linked = {**run_case.linked, **ride_case.linked}
        acts = {**run_case.runs, **ride_case.acts}
        feedback = {**run_case.feedback, **ride_case.feedback}
        ride_case.links[ride_case.key(1, 3)] = "missed"
        links[ride_case.key(1, 3)] = "missed"
        feedback[ride_case.key(1, 0)] = pr.Feedback(4, 6, False)  # pain after a ride: the rides hold
        out = pr.review_plan(PID, b, W, TODAY, links, linked, acts, feedback, pr.Health())
        self.assertEqual(out["sports"], ["run", "bike"])
        self.assertEqual(out["metrics"]["by_sport"]["run"]["planned_km"], 50.0)
        self.assertEqual(out["metrics"]["by_sport"]["bike"]["unit"], "min")
        self.assertTrue(out["changes"])
        self.assertEqual({c["sport"] for c in out["changes"]}, {"bike"})  # the runs were all done, no pain
        out = pr.review_plan(
            PID, b, W, TODAY, links, linked, acts, feedback, pr.Health(flags=("short_nights",), short_nights=4)
        )
        a2 = {c["sport"]: c for c in out["changes"] if c["rule"] == "A2"}
        self.assertEqual(set(a2), {"run", "bike"})
        self.assertEqual(a2["run"]["to"]["km"], 39.0)
        self.assertNotEqual(a2["run"]["change_id"], a2["bike"]["change_id"])
        # the run's change id is the one a run-only plan gets
        self.assertEqual(a2["run"]["change_id"], pr.change_id(PID, W, "A2", "early_deload"))

    def test_a4_slows_no_band_in_a_plan_of_several_sports(self):
        # Re-review 1.2.0 REVIEW-1: A4 proposed easy_band for the runs of a multisport plan, and the accepted
        # version stored easy_band_slowdown, which check_inputs refuses there (its run planner never reads it)
        import test_plan_review as tpr

        case = tpr.Review("test_a4_easy_rpe_two_weeks")
        case.setUp()
        for key in ("20271123-run", "20271126-run", "20271130-run", "20271203-run"):
            case.feedback[key] = pr.Feedback(6, 0, False)
        b = tpr.body()
        args = (case.today, case.links, case.linked, case.runs, case.feedback, case.health)
        self.assertIn(
            ("A4", "easy_band"), {(c["rule"], c["kind"]) for c in pr.review_plan(PID, b, tpr.W, *args)["changes"]}
        )
        for inputs in (
            {"plan_sports": ["run", "swim"]},
            {"sport": "tri"},
            {"sport": "bike", "plan_sports": ["run", "bike"]},
        ):
            with self.subTest(inputs=inputs):
                out = pr.review_plan(PID, dict(b, inputs=inputs), tpr.W, *args)
                self.assertEqual(sorted((c["rule"], c["kind"]) for c in out["changes"]), [("A4", "cut_week")])
        rides = SportReview("test_quiet_week_has_no_change")
        rides.setUp()
        mixed = copy.deepcopy(b)  # rides scheduled, inputs not saying so: still no band
        for w, extra in zip(mixed["weeks"], rides.body["weeks"]):
            w["sessions"] = w["sessions"] + extra["sessions"]
        self.assertFalse(pr.runs_only(mixed))
        out = pr.review_plan(
            PID,
            mixed,
            tpr.W,
            case.today,
            {**case.links, **rides.links},
            {**case.linked, **rides.linked},
            {**case.runs, **rides.acts},
            {**case.feedback, **rides.feedback},
            case.health,
        )
        self.assertNotIn("easy_band", [c["kind"] for c in out["changes"]])
        self.assertIn(("run", "cut_week"), [(c["sport"], c["kind"]) for c in out["changes"]])


def golden(name):
    with open(os.path.join(GOLDEN_DIR, f"{name}.json"), encoding="ascii") as fh:
        return json.load(fh)["plan"]


GOLDENS = {"g9": "bike", "g10": "bike", "g11": "swim", "g12": "swim"}
# The triathlon goldens: their weeks hold rides beside swims and runs, in the multisport entry shape.
MULTI_GOLDENS = ("g13", "g14", "g15", "g16")


def week_of(plan, start):
    return next(w for w in plan["weeks"] if w["start"] == start)


def total(week, sport):
    return sum(pr.amount_of(s, sport) for s in week["sessions"] if s.get("role") not in ("race", "b_race"))


def bike_total(week):
    return sum(
        pr.amount_of(s, "bike")
        for s in week["sessions"]
        if s.get("role") not in ("race", "b_race") and pr.session_sport(s) == "bike"
    )


class SportAccept(unittest.TestCase):
    """Accepted ride and swim changes patch the stored goldens: only sessions after today change, never up."""

    def apply(self, plan, today, *edits):
        changes = [{"change_id": "c%016x" % i, "kind": "cut_week", "edits": [e]} for i, e in enumerate(edits)]
        return pr.apply_changes(plan, changes, today)

    def assert_safe(self, base, new, today):
        self.assertEqual(pr.no_raise_all(base, new, today), [])
        self.assertLessEqual(set(pr.all_patch_problems(new, today)), set(pr.all_patch_problems(base, today)))
        now = {s["key"]: s for w in new["weeks"] for s in w["sessions"]}
        for w in base["weeks"]:
            for s in w["sessions"]:
                if s["date"] <= today.isoformat():
                    self.assertEqual(now.get(s["key"]), s, s["key"])

    def cases(self):
        """Each golden with its first normal week from the fourth on that has a quality and a long session,
        reviewed on the Sunday before it."""
        for name, sport in GOLDENS.items():
            plan = golden(name)
            normal = [w for w in plan["weeks"] if w["kind"] == "normal"][3:]
            target = next(
                w
                for w in normal
                if {s["role"] for s in w["sessions"]} & set(pr.SPORT_QUALITY[sport])
                and any(s["role"] == "long" for s in w["sessions"])
            )
            today = dt.date.fromisoformat(target["start"]) - dt.timedelta(days=1)
            yield name, sport, plan, target["start"], today

    def test_cap_week_cuts_only_later_sessions(self):
        for name, sport, plan, start, today in self.cases():
            with self.subTest(plan=name):
                before = total(week_of(plan, start), sport)
                limit = round(before * 0.8)
                new, accepted, refused, applied = self.apply(
                    plan, today, {"op": "cap_week", "sport": sport, "week_start": start, "amount": limit}
                )
                if name == "g9":  # its easy rides go first and the week would be under 80% easy: refused
                    self.assertEqual(([r["rule"] for r in refused], applied), (["bike_easy_share"], []))
                    self.assertEqual(new["weeks"], plan["weeks"])
                    continue
                self.assertEqual((refused, applied), ([], accepted))
                week = week_of(new, start)
                self.assertLessEqual(total(week, sport), limit + pr.SPORT_EPS[sport])
                self.assertLess(total(week, sport), before)
                entry = week["sports"][sport]
                self.assertEqual(entry["planned_min" if sport == "bike" else "planned"], round(total(week, sport)))
                self.assertNotEqual(new["content_hash"], plan["content_hash"])
                self.assertEqual(new["review"]["applied"], applied)
                self.assert_safe(plan, new, today)

    def test_a_multisport_plans_ride_totals_keep_the_planners_keys(self):
        """A triathlon or multisport plan stores a week's rides as {unit, target, planned, long} (a bike-only
        plan as {target_min, planned_min, long_min}). An accepted ride change updates the keys the entry has
        and adds none (1.2.0 left `planned` and `long` stale there and added `planned_min` and `long_min`)."""
        for name in MULTI_GOLDENS:
            plan = golden(name)
            with self.subTest(plan=name):
                normal = [w for w in plan["weeks"] if w["kind"] == "normal"][3:]
                target = next(
                    w
                    for w in normal
                    if any(s["role"] == "long" and pr.session_sport(s) == "bike" for s in w["sessions"])
                )
                start = target["start"]
                today = dt.date.fromisoformat(start) - dt.timedelta(days=1)
                before = dict(target["sports"]["bike"])
                self.assertEqual(sorted(before), ["long", "planned", "target", "unit"])
                rides_before = bike_total(target)
                long_ride = next(s for s in target["sessions"] if s["role"] == "long" and pr.session_sport(s) == "bike")
                new, accepted, refused, applied = self.apply(
                    plan,
                    today,
                    {"op": "cap_week", "sport": "bike", "week_start": start, "amount": round(rides_before * 0.8)},
                    {
                        "op": "cap_long",
                        "sport": "bike",
                        "week_start": start,
                        "amount": pr.amount_of(long_ride, "bike") - 15,
                    },
                )
                self.assertIn("c%016x" % 0, applied, refused)
                week = week_of(new, start)
                entry = week["sports"]["bike"]
                self.assertEqual(sorted(entry), sorted(before))
                self.assertLess(bike_total(week), rides_before)
                self.assertEqual(entry["planned"], round(bike_total(week)))
                longs = [
                    pr.amount_of(s, "bike")
                    for s in week["sessions"]
                    if s["role"] == "long" and pr.session_sport(s) == "bike"
                ]
                self.assertEqual(entry["long"], round(max(longs)) if longs else None)
                self.assertEqual((entry["unit"], entry["target"]), (before["unit"], before["target"]))
                for sport in ("run", "swim"):  # the other sports' entries are not touched
                    self.assertEqual(week["sports"].get(sport), target["sports"].get(sport))
                self.assert_safe(plan, new, today)

    def test_cut_week_and_cap_long(self):
        """Each change applies, or is refused by the rule it would break (a week under the easy share, a long
        session under the planner's shortest): never a raise."""
        applied_any = set()
        for name, sport, plan, start, today in self.cases():
            with self.subTest(plan=name):
                long = next(s for s in week_of(plan, start)["sessions"] if s["role"] == "long")
                amount = pr.amount_of(long, sport) - (30 if sport == "bike" else 200)
                new, accepted, refused, applied = self.apply(
                    plan,
                    today,
                    {"op": "cut_week", "sport": sport, "week_start": start, "share": 0.1},
                    {"op": "cap_long", "sport": sport, "week_start": start, "amount": amount},
                )
                self.assertEqual(sorted(accepted + [r["change_id"] for r in refused]), ["c%016x" % 0, "c%016x" % 1])
                self.assertLessEqual(
                    {r["rule"] for r in refused}, {f"{sport}_easy_share", f"{sport}_long_min", f"{sport}_long_step"}
                )
                long_min = 1500 if sport == "swim" else 45
                # a week of only quality rides and the long ride (G9 since its long ride builds toward the event,
                # 1.2.0 app test) is refused by the easy share, the rule a shorter long ride would break
                easy_refused = any(
                    r["change_id"] == "c%016x" % 1 and r["rule"] == f"{sport}_easy_share" for r in refused
                )
                if amount >= long_min + 1 and not easy_refused:
                    self.assertIn("c%016x" % 1, applied)
                    new_long = next(s for s in week_of(new, start)["sessions"] if s["role"] == "long")
                    self.assertLessEqual(pr.amount_of(new_long, sport), amount)
                elif not easy_refused:
                    self.assertEqual([r["rule"] for r in refused if r["change_id"] == "c%016x" % 1], ["swim_long_min"])
                applied_any.update((name, c) for c in applied)
                self.assert_safe(plan, new, today)
        self.assertIn(("g11", "c%016x" % 0), applied_any)
        self.assertIn(("g10", "c%016x" % 1), applied_any)

    def test_easy_quality_and_easy_day(self):
        for name, sport, plan, start, today in self.cases():
            with self.subTest(plan=name):
                quality = pr.SPORT_QUALITY[sport]
                new, _acc, refused, applied = self.apply(
                    plan, today, {"op": "easy_quality", "sport": sport, "week_start": start}
                )
                self.assertEqual((refused, len(applied)), ([], 1))
                self.assertFalse([s for s in week_of(new, start)["sessions"] if s["role"] in quality])
                self.assert_safe(plan, new, today)
                q = next(s for s in week_of(plan, start)["sessions"] if s["role"] in quality)
                day = dt.date.fromisoformat(q["date"])
                new, _acc, refused, applied = self.apply(
                    plan, day, {"op": "easy_day", "sport": sport, "date": q["date"]}
                )
                self.assertEqual((refused, len(applied)), ([], 1))
                eased = next((s for s in week_of(new, start)["sessions"] if s["key"] == q["key"]), None)
                self.assertTrue(eased is None or eased["role"] in pr.SPORT_EASY[sport])
                self.assertEqual(pr.no_raise_all(plan, new, day - dt.timedelta(days=1)), [])

    def test_refusals(self):
        plan = golden("g9")
        start = [w for w in plan["weeks"] if w["kind"] == "normal"][3]["start"]
        today = dt.date.fromisoformat(start)
        _new, accepted, refused, _applied = self.apply(
            plan,
            today,
            {"op": "easy_band", "sport": "bike", "slowdown": 0.03},
            {"op": "cap_week", "sport": "rowing", "week_start": start, "amount": 10},
            {"op": "cap_week", "sport": "bike", "week_start": "2027-11-22", "amount": 10},
            {"op": "cap_long", "sport": "bike", "week_start": start, "amount": 20},
            {"op": "cap_week", "week_start": start, "km": 5.0},
        )
        self.assertEqual([r["rule"] for r in refused], ["unknown_edit", "unknown_sport", "past_week", "bike_long_min"])
        self.assertEqual(accepted, ["c%016x" % 4])  # a run cap on a plan without runs changes nothing

    def test_run_only_apply_is_unchanged(self):
        import test_plan_review as tpr

        stored = tpr.Accept.stored if hasattr(tpr.Accept, "stored") else None
        if stored is None:
            tpr.Accept.setUpClass()
            stored = tpr.Accept.stored
        self.assertEqual(pr.plan_sports_of(stored), ["run"])
        today = dt.date(2027, 12, 8)
        self.assertEqual(pr.all_patch_problems(stored, today), pr.patch_problems(stored, today))
        edit = {"op": "cap_week", "week_start": "2027-12-13", "km": 30.0}
        a = pr.apply_changes(stored, [{"change_id": "c" + "1" * 16, "kind": "cut_week", "edits": [edit]}], today)
        self.assertEqual(pr.no_raise_all(stored, a[0], today), pr.no_raise(stored, a[0], today))

    def test_done_volume_counts_in_the_current_week(self):
        plan = copy.deepcopy(golden("g11"))
        start = [w for w in plan["weeks"] if w["kind"] == "normal"][3]["start"]
        week = week_of(plan, start)
        swims = [s for s in week["sessions"] if s["role"] != "race"]
        today = dt.date.fromisoformat(swims[1]["date"])
        links = {swims[0]["key"]: "partial"}
        done = pr.done_km(plan, links, {swims[0]["key"]: 1}, {1: pr.Run(pr.Km(0.5), None, sport="swim", minutes=10.0)})
        self.assertEqual(done, {swims[0]["key"]: 500.0})
        limit = total(week, "swim") - 1000
        edit = {"op": "cap_week", "sport": "swim", "week_start": start, "amount": limit}
        as_planned = pr.apply_changes(
            plan, [{"change_id": "c" + "1" * 16, "kind": "cut_week", "edits": [edit]}], today
        )[0]
        less_done = pr.apply_changes(
            plan, [{"change_id": "c" + "1" * 16, "kind": "cut_week", "edits": [edit]}], today, done
        )[0]
        self.assertGreaterEqual(total(week_of(less_done, start), "swim"), total(week_of(as_planned, start), "swim"))


# Each rule the review checks a patch by and the engine invariant it is ("session_min": the planner builds no ride
# or swim under its smallest, so the engine has no invariant of it and the review finds none on a built plan).
REVIEW_RULES_OF = {
    "run": {"long_step": "long_step", "easy_min_km": "long_cap", "easy_share": "easy_share"},
    "bike": {"bike_long_step": "long_step", "bike_session_min": None, "bike_easy_share": "easy_share"},
    "swim": {"swim_long_step": "long_step", "swim_session_min": None, "swim_easy_share": "easy_share"},
}


def first_day(plan):
    return dt.date.fromisoformat(next(w["start"] for w in plan["weeks"] if w["kind"] != "week0"))


class EngineRules(unittest.TestCase):
    """Review 1.2.4: the review checks a patch by the engine's own rules (plan_engine.stored_run_problems,
    plan_ride.stored_ride_problems, plan_swim.stored_swim_problems) week by week, so it reads a plan as the engine
    does. Before, its own copies of three rules found problems on 6 of the 19 goldens the engine passed (G1's
    strides runs and the triathlons' brick runs under the easy minimum, G4's 80% easy counted without the timed
    jogs, G16's long ride after the B race stepped from the one rule 7 held), cut G16's long rides after the B
    race when a ride change was accepted, and let a change break 80% easy in one week once another week broke
    it."""

    def test_every_golden_reads_as_the_engine_reads_it(self):
        for n in range(1, 20):
            plan = golden(f"g{n}")
            failed = {str(f["id"]) for f in plan["invariants"]["failed"]}
            checked = set(plan["invariants"]["checked"]) | failed
            # from the plan's first day on: every week is after today
            found = set(pr.all_patch_problems(plan, first_day(plan) - dt.timedelta(days=1)))
            for sport in pr.plan_sports_of(plan):
                for rule, engine in REVIEW_RULES_OF[sport].items():
                    with self.subTest(plan=f"G{n}", rule=rule):
                        if engine is None:
                            self.assertNotIn(rule, found)
                            continue
                        own = f"{sport}.{engine}" if f"{sport}.{engine}" in checked else engine
                        self.assertIn(own, checked)
                        self.assertEqual(rule in found, own in failed)

    def test_stored_runs_time_and_step_as_the_built_plan(self):
        """The stored sessions give the engine's own numbers: each week's quality and total time (hard_seconds)
        and which long runs the 2 km step counts from (late_long_days, rule 7's B-race holds)."""
        import test_plan_engine as tpe

        for name, case in tpe.GOLDEN.items():
            with self.subTest(plan=name):
                built = pe.build_plan(case["inputs"], case["snapshot"], what_if_runs=False)
                ctx, weeks = built["_check"]["ctx"], built["_check"]["weeks"]
                answer = pe.plan_answer(built)
                inputs = pr.stored_inputs(answer)
                self.assertIsNotNone(inputs)
                plan_bands = {}
                for w in answer["weeks"]:
                    for raw in pe.stored_sessions(w, "run"):
                        pe._stored_bands(raw.get("steps"), pe.history_session(raw).steps, plan_bands)
                rules = pe.rules_for(pe.RULES, inputs)
                for w, wj in zip(weeks, answer["weeks"]):
                    hard = sum(pe.hard_seconds(s, ctx.paces)[0] for s in w.sessions if s.counts)
                    whole = sum(pe.hard_seconds(s, ctx.paces)[1] for s in w.sessions if s.counts)
                    got = pe.stored_run_hard(pe.stored_sessions(wj, "run"), plan_bands, bool(plan_bands), rules)
                    self.assertAlmostEqual(got[0], hard, places=6)
                    self.assertAlmostEqual(got[1], whole, places=6)
                    longs = [s for s in w.sessions if s.role == "long"]
                    if w.kind == "normal" and longs:
                        engine = (ctx.inputs.race_date - longs[0].date).days >= int(
                            ctx.rules["late_long_days"]
                        ) and pe.step_counts(dataclasses.replace(ctx, rules=ctx.rules), longs[0], weeks)
                        stored = (inputs.race_date - longs[0].date).days >= int(rules["late_long_days"]) and all(
                            pe.b_window_side(rules, bw, longs[0].date, pe.long_run_weekday(inputs)) is None
                            for bw in pe.b_windows_of_answer(answer.get("b_races"))
                        )
                        self.assertEqual(stored, engine, longs[0].date)

    def test_a_ride_change_keeps_the_long_rides_after_a_b_race(self):
        """G16 (a 70.3 with an olympic B race): rule 7 holds the long ride 8 days before the B race at 120 min and
        the long rides after it return to 180, 185, 185 min, stepping from the 175 min before it (rules v5, C5).
        A ride change accepted before the race leaves them so (before: 140, 160, 180, unnamed)."""

        def after_race(p):
            return {
                s["date"]: s["minutes"]
                for w in p["weeks"]
                for s in w["sessions"]
                if pr.session_sport(s) == "bike" and s["role"] == "long" and "2028-04-30" < s["date"] < "2028-05-22"
            }

        plan = golden("g16")
        self.assertEqual(sorted(after_race(plan).values()), [180, 185, 185])
        change = {
            "change_id": "c" + "2" * 16,
            "kind": "cut_week",
            "edits": [{"op": "cap_long", "sport": "bike", "week_start": "2027-12-27", "amount": 130}],
        }
        new, accepted, refused, applied = pr.apply_changes(plan, [change], dt.date(2027, 12, 19))
        self.assertEqual((refused, applied), ([], [change["change_id"]]))
        self.assertEqual(after_race(new), after_race(plan))
        self.assertEqual(pr.applied_weeks(new, applied), {change["change_id"]: ["2027-12-27"]})

    def test_every_week_a_change_alters_is_named(self):
        """A long ride cut from 150 to 120 min is the next normal week's step reference: its 155 min long ride
        becomes 140 (+20 min), the one after it (160) keeps the step. The answer names both weeks."""
        plan = golden("g16")
        cid = "c" + "3" * 16
        change = {
            "change_id": cid,
            "kind": "cut_week",
            "edits": [{"op": "cap_long", "sport": "bike", "week_start": "2028-01-24", "amount": 120}],
        }
        new, _accepted, refused, applied = pr.apply_changes(plan, [change], dt.date(2027, 12, 19))
        self.assertEqual((refused, applied), ([], [cid]))
        self.assertEqual(pr.applied_weeks(new, applied), {cid: ["2028-01-24", "2028-01-31"]})
        self.assertEqual(pr.changed_weeks(plan, new), ["2028-01-24", "2028-01-31"])
        longs = {
            s["date"]: s["minutes"]
            for w in new["weeks"]
            for s in w["sessions"]
            if pr.session_sport(s) == "bike" and s["role"] == "long"
        }
        self.assertEqual((longs["2028-01-29"], longs["2028-02-05"], longs["2028-02-12"]), (120, 140, 160))
        self.assertEqual(pr.no_raise_all(plan, new, dt.date(2027, 12, 19)), [])

    def test_a_change_is_checked_week_by_week(self):
        """G3 with its deload week capped by hand (its long run and easy runs gone: 69% easy). A week cap that
        breaks 80% easy in another week is still refused; one that keeps it applies."""
        stored = copy.deepcopy(golden("g3"))
        held = week_of(stored, "2027-12-20")
        held["sessions"] = [s for s in held["sessions"] if s["role"] not in ("easy", "long")]
        today = dt.date(2027, 12, 12)
        self.assertEqual(set(pr.patch_problems(stored, today)), {"easy_share"})
        low = {
            "change_id": "c" + "4" * 16,
            "kind": "cut_week",
            "edits": [{"op": "cap_week", "week_start": "2027-12-13", "km": 31.4}],
        }
        _new, _accepted, refused, applied = pr.apply_changes(stored, [low], today)
        self.assertEqual(applied, [])
        self.assertEqual([(r["rule"], r["value"]) for r in refused], [("easy_share", "week of 2027-12-13: 76% easy")])
        mild = {
            "change_id": "c" + "5" * 16,
            "kind": "cut_week",
            "edits": [{"op": "cap_week", "week_start": "2027-12-13", "km": 40.0}],
        }
        _new, _accepted, refused, applied = pr.apply_changes(stored, [mild], today)
        self.assertEqual((refused, applied), ([], [mild["change_id"]]))


class WhatIf(unittest.TestCase):
    """v4 step E: a bike or swim plan's what-if variants (goal +-5%, one quality session fewer or more)."""

    def test_variants_per_sport(self):
        for name, sport in GOLDENS.items():
            with self.subTest(plan=name):
                plan = golden(name)
                variants = plan["what_if"]
                self.assertTrue(variants)
                unit = {"bike": "min", "swim": "m"}[sport]
                for v in variants:
                    self.assertTrue(v["invariants_ok"], v)
                    self.assertEqual(v["unit"], unit)
                    self.assertIn(v["quality"], (0, 1, 2))
                names = [v["variant"] for v in variants]
                if plan["inputs"].get("goal_time_s"):
                    self.assertEqual(names[:2], ["goal_minus_5pct", "goal_plus_5pct"])
                field = f"{sport}_quality"
                quality = plan["inputs"].get(field, 2)
                expect = [f"{field}_{n}" for n in (quality - 1, quality + 1) if 0 <= n <= 2]
                self.assertEqual([n for n in names if n.startswith(field)], expect)

    def test_goal_delta_is_five_percent(self):
        plan = golden("g10")
        goal = plan["inputs"]["goal_time_s"]
        delta, _names = pe.what_if_goal_delta(
            dataclasses.replace(pe.PlanInputs(race_date=dt.date(2028, 3, 18)), race_distance="custom", goal_time_s=goal)
        )
        self.assertEqual(delta, 675)
        self.assertEqual([v["goal_time"] for v in plan["what_if"][:2]], [pe.hms(goal - delta), pe.hms(goal + delta)])


class RunAndSportReviewPin(unittest.TestCase):
    """1.4.1 review R4: review_week and review_sport_week share their A2 ladder, A6 evidence and health metrics.
    This pins the full answers (changes, reasons, evidence, metrics, key order) of a run, a ride and a swim week
    for every A2 branch, a red day and four kinds of feedback, so the shared code changes nothing."""

    PIN = "f498c9fdaccf7b79a12429ac54a932a870b415fb174d466790d88ebcfcc39521"
    HEALTH = {
        "quiet": pr.Health(),
        "hrv_drop": pr.Health(flags=("hrv_down",), hrv_7d=50.0, hrv_28d=56.0, acwr=1.4),
        "hrv_range": pr.Health(flags=("hrv_down",), acwr=1.6),
        "short_nights": pr.Health(flags=("short_nights",), short_nights=4, acwr=1.6),
        "acwr_rpe": pr.Health(acwr=1.6),
        "red": pr.Health(today_level="red", today_caps=("no_hard",)),
    }

    def test_answers_are_unchanged(self):
        import test_plan_review as tpr

        out = {}
        run = tpr.Review("test_quiet_week_has_no_change")
        run.setUp()
        bike = SportReview("test_quiet_week_has_no_change")
        bike.setUp()
        swim = SwimReview("test_quiet_week_has_no_change")
        swim.setUp()
        for name, case in (("run", run), ("bike", bike), ("swim", swim)):
            for label, health in self.HEALTH.items():
                for rpe, pain, sharp in ((4, 0, False), (7, 0, False), (4, 5, False), (4, 2, True)):
                    for k in list(case.feedback):
                        case.feedback[k] = pr.Feedback(rpe, pain, sharp)
                    out[f"{name}/{label}/{rpe}/{pain}/{sharp}"] = case.review(health=health)
        rules = sorted({c["rule"] for v in out.values() for c in v["changes"]})
        self.assertEqual(rules, ["A2", "A4", "A6"])
        self.assertEqual(hashlib.sha256(json.dumps(out, default=str).encode()).hexdigest(), self.PIN)


if __name__ == "__main__":
    unittest.main()
