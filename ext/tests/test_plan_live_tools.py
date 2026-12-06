"""Tools, overrides and texts: the defects the owner's live test of release candidate 1.2.0 found (2026-11-30),
each kept as a regression test. Standard library only; fictional numbers.

1. A warning named an internal design code: b_race_other_sport said "(hard-day spacing, D5)", a bike plan's
   b_race_capped "(rule 7)".
2. An edit naming the race's own key ("20270307-race") was refused as unknown_session, "a session key of this
   plan": the key is one. It is refused as race_session, "the A race and the B races cannot be edited".
3. A swim race week held one swim on its first open day and nothing for four days before the race, and warned
   "swims stop at 2000 m" for it: the race week now holds short openers on the days nearest the race.
4. A swim plan's acwr counted days over the cap (days_over) with no held day and no warning; a swim or bike
   plan answered the run inputs it never uses; plan_assess answered vo2max null without listing it missing.
5. plan_preview with a plan_id and new inputs dropped the stored version's applied edits: they are carried into
   the rebuild (a stored edit that no longer fits is refused and said so), and given overrides replace them.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
import unittest

import plan_engine as pe
import plan_multi as pm
import plan_tools as pt
from test_plan_bike import GOLDEN as BIKE
from test_plan_engine import GOLDEN
from test_plan_multi import GOLDEN as MULTI
from test_plan_swim import GOLDEN as SWIM

D = dt.date
TODAY = D(2027, 11, 24)
# a design-doc code (D1..D6) or a bare rule number in brackets: never in an athlete-facing text
INTERNAL_CODE = re.compile(r"\bD[1-9]\b|\((?:rule|item|step) [0-9A-Z]+\)")


def _texts(plan):
    out = [w.get("detail") or "" for w in plan["warnings"]]
    out += [str(r.get("limit") or "") for r in (plan.get("overrides") or {}).get("refused", [])]
    return out


def _with(case, *overrides, **kw):
    return pe.build_plan(
        dataclasses.replace(case["inputs"], overrides=tuple(overrides), **kw), case["snapshot"], what_if_runs=False
    )


def _key(day, slot="race"):
    return f"{day.strftime('%Y%m%d')}-{slot}"


class NoInternalCodes(unittest.TestCase):
    def test_a_b_race_of_another_sport_says_why_in_plain_words(self):
        case = GOLDEN["G7"]
        plan = pe.build_plan(
            dataclasses.replace(case["inputs"], b_races=(pe.BRace(D(2028, 1, 23), "swim"),)),
            case["snapshot"],
            what_if_runs=False,
        )
        other = [w for w in plan["warnings"] if w["id"] == "b_race_other_sport"]
        self.assertEqual(len(other), 1)
        self.assertIn("a swim B race does not change the run sessions", other[0]["detail"])
        for text in _texts(plan):
            self.assertIsNone(INTERNAL_CODE.search(text), text)

    def test_a_held_long_ride_names_no_rule_number(self):
        case = BIKE["G9"]
        plan = pe.build_plan(
            dataclasses.replace(case["inputs"], b_races=(pe.BRace(D(2028, 2, 6), "tri_full"),)),
            case["snapshot"],
            what_if_runs=False,
        )
        self.assertIn("b_race_capped", [w["id"] for w in plan["warnings"]])
        for text in _texts(plan):
            self.assertIsNone(INTERNAL_CODE.search(text), text)


class RaceSessionEdits(unittest.TestCase):
    def assertRaceRefused(self, plan, n):
        refused = plan["overrides"]["refused"]
        self.assertEqual(len(refused), n, refused)
        for r in refused:
            self.assertEqual(
                (r["rule"], r["limit"]), ("race_session", "the A race and the B races cannot be edited"), r
            )
        self.assertEqual(plan["overrides"]["applied"], [])

    def test_a_run_plan_refuses_its_race_by_key_and_by_day(self):
        case = GOLDEN["G1"]
        race = case["inputs"].race_date
        plan = _with(
            case,
            pe.Override(kind="easy", key=_key(race)),
            pe.Override(kind="cap_long", date=race, km=10.0),
            pe.Override(kind="move", key=_key(race), date=race - dt.timedelta(days=1)),
            pe.Override(kind="cap_km", date=race, km=5.0),
        )
        self.assertRaceRefused(plan, 4)
        self.assertEqual(plan["overrides"]["refused"][0]["value"], _key(race))

    def test_a_b_race_key_is_a_race_session_and_an_unknown_key_stays_unknown(self):
        case = GOLDEN["G1"]
        b = case["inputs"].b_races[0]
        self.assertRaceRefused(_with(case, pe.Override(kind="easy", key=_key(b.date, "b"))), 1)
        other = _with(case, pe.Override(kind="easy", key="20991231-run"))
        self.assertEqual(other["overrides"]["refused"][0]["rule"], "unknown_session")

    def test_a_swim_plan_and_a_triathlon_refuse_the_race_too(self):
        swim = SWIM["G11"]
        self.assertRaceRefused(_with(swim, pe.Override(kind="easy", key=_key(swim["inputs"].race_date))), 1)
        tri = MULTI["G13"]
        self.assertRaceRefused(_with(tri, pe.Override(kind="easy", key=_key(tri["inputs"].race_date))), 1)


COUNTED = re.compile(r"^(\d+) (?:[A-Za-z ]+ )?week\(s\)|passes [0-9.]+ on (\d+) days")


class WarningsNameEveryDate(unittest.TestCase):
    def test_a_warning_that_counts_weeks_or_days_lists_them_all(self):
        seen = 0
        for case in (MULTI["G13"], MULTI["G15"], MULTI["G16"]):
            plan = pe.build_plan(case["inputs"], case["snapshot"], what_if_runs=False)
            for w in plan["warnings"]:
                m = COUNTED.search(w["detail"])
                if m:
                    n = int(m.group(1) or m.group(2))
                    self.assertEqual(len(w["dates"]), n, w)
                    seen += n > 5
        self.assertGreater(seen, 0)  # a warning over more than 5 weeks was checked

    def test_the_load_cap_floor_lists_every_day_it_holds(self):
        # a fictional 70.3 triathlete whose last two weeks were small: the first weeks stay over the cap with
        # nothing left to cut on more than 5 days (G14 holds none since its easy rides leave the runs their days:
        # the warning and the held days agree there too)
        snap = pm.sample_snapshot(TODAY, [50] * 6 + [15, 15], [7] * 6 + [2, 2], [4000] * 6 + [1000, 1000])
        inputs = pt.plan_inputs(TODAY, "2028-06-04", sport="tri", tri_preset="70.3")
        for plan in (
            pe.build_plan(MULTI["G14"]["inputs"], MULTI["G14"]["snapshot"], what_if_runs=False),
            pe.build_plan(inputs, snap, what_if_runs=False),
        ):
            floor = next((w for w in plan["warnings"] if w["id"] == "acwr_floor"), None)
            held = next((h for h in plan["invariants"]["held"] if h["id"] == "acwr_cap"), None)
            self.assertEqual(len(floor["dates"]) if floor else 0, held["days"] if held else 0)
        assert held is not None
        self.assertGreater(held["days"], 5)

    def test_a_triathlons_own_counting_warnings_list_every_week(self):
        # long_ride_shortened and quality_not_kept (the owner's live test, triathlons) count weeks too
        snap = pm.sample_snapshot(TODAY, [40, 42, 38, 44, 40, 43, 41, 42], [4.0] * 8, [1800] * 8, swim_pace_s=200.0)
        inputs = pt.plan_inputs(
            TODAY, "2028-03-12", sport="tri", tri_preset="sprint", swim_quality="1", swim_days="tue,wed,thu,sat,sun"
        )
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        said = {w["id"]: w for w in plan["warnings"] if w["id"] in ("long_ride_shortened", "quality_not_kept")}
        self.assertEqual(set(said), {"long_ride_shortened", "quality_not_kept"})
        cut = said["long_ride_shortened"]
        self.assertEqual(len(cut["dates"]), int(cut["detail"].split(" ", 1)[0]))
        kept = said["quality_not_kept"]
        self.assertEqual(len(kept["dates"]), int(re.search(r"but (\d+) of", kept["detail"]).group(1)))
        self.assertGreater(len(cut["dates"]) + len(kept["dates"]), 10)


class SportMovesNameTheirRule(unittest.TestCase):
    """A triathlon (G16), week 3: Tue 14 Dec long swim and strides run, Wed 15 easy run and sweet-spot ride, Thu 16
    easy run and technique swim, Fri 17 easy ride, Sat 18 long ride, Sun 19 long run; week 4 (a deload): Tue 21
    technique swim, Thu 23 easy swim; week 6: Wed 5 Jan easy run and easy ride, Thu 6 threshold run and technique
    swim; swim days Tue, Thu, Sat, Sun."""

    def refused(self, *overrides):
        plan = _with(MULTI["G16"], *overrides)
        return [(r["rule"], r["value"]) for r in plan["overrides"]["refused"]]

    def test_a_swim_day_holding_the_plans_own_swim_is_one_swim_a_day(self):
        self.assertEqual(
            self.refused(pe.Override(kind="move", key="20271223-swim", date=D(2027, 12, 21))),
            [("one_session_per_sport_per_day", "2027-12-21")],
        )

    def test_a_ride_day_with_two_sessions_says_so(self):
        self.assertEqual(
            self.refused(pe.Override(kind="move", key="20280105-bike", date=D(2028, 1, 6))),
            [("max_sessions_per_day", "2028-01-06: 3 sessions")],
        )

    def test_a_day_that_is_no_swim_day_stays_not_a_swim_day(self):
        self.assertEqual(
            self.refused(pe.Override(kind="move", key="20271214-swim", date=D(2027, 12, 15))),
            [("not_a_swim_day", "2027-12-15")],
        )


def _relaxed(plan):
    return [(w["dates"], w["detail"]) for w in plan["warnings"] if w["id"] == "override_relaxed"]


class RelaxedOnTheFinalPlan(unittest.TestCase):
    def test_a_later_edit_that_gives_the_week_an_easy_run_leaves_no_warning_about_it(self):
        # G1 week 5 (27 Dec - 2 Jan): one easy run and a quality session. Resting the easy run leaves the week
        # without one; making the quality session easy gives it one again
        case = GOLDEN["G1"]
        week = next(
            w for w in pe.build_plan(case["inputs"], case["snapshot"], what_if_runs=False)["weeks"] if w["week"] == 5
        )
        easy = next(s for s in week["sessions"] if s["role"] == "easy")
        quality = next(s for s in week["sessions"] if s["role"] in pe.QUALITY_ROLES)
        rest = pe.Override("rest", date=D.fromisoformat(easy["date"]))
        alone = _with(case, rest)
        self.assertEqual(len(_relaxed(alone)), 1)
        self.assertEqual(_relaxed(alone)[0][0], [week["start"], week["end"]])
        self.assertIn("easy_share: week 5: no easy run", _relaxed(alone)[0][1])
        both = _with(case, rest, pe.Override("easy", key=quality["key"]))
        self.assertEqual(len(both["overrides"]["applied"]), 2)
        self.assertEqual(_relaxed(both), [])  # the final week 5 has its easy run and is 80% easy

    def test_a_ride_plan_names_only_the_weeks_its_edit_touches_with_their_limits(self):
        case = BIKE["G9"]
        week = next(
            w for w in pe.build_plan(case["inputs"], case["snapshot"], what_if_runs=False)["weeks"] if w["week"] == 9
        )
        long_ride = next(s for s in week["sessions"] if s["role"] == "long")
        plan = _with(case, pe.Override("rest", date=D.fromisoformat(long_ride["date"])))
        relaxed = _relaxed(plan)
        self.assertEqual(len(relaxed), 1)
        dates, detail = relaxed[0]
        self.assertEqual(dates, [week["start"], week["end"]])
        self.assertIn("growth_cap: week 10: ", detail)  # the next normal week grows from the rested one
        self.assertIn("(under 80% of the week easy)", detail)
        for later in ("week 12", "week 16"):  # the deloads the edit does not touch
            self.assertNotIn(later, detail)
        for m in re.finditer(r"([0-9.]+) (min|m|km) > ([0-9.]+) \2", detail):
            self.assertNotEqual(m.group(1), m.group(3), detail)

    def test_the_next_long_run_after_a_blocked_week_is_still_named(self):
        # found by the Hypothesis properties: the long run of 9 Dec made easy, then a blocked week (14-20 Dec)
        # with no long run: the next long run (28 Dec) steps from the edited week, after the gap, and is named
        snap = pe.Snapshot(
            today=D(2026, 11, 25),
            week_m=(pe.Meters(8000.0),) * 7 + (pe.Meters(46371.0),),
            week_runs=(4,) * 8,
            longest_run_8w_m=pe.Meters(5000.0),
            prediction_s=(("marathon", 13200), ("half", 6300)),
        )
        inputs = pe.PlanInputs(
            race_date=D(2027, 1, 4),
            run_days=(0, 1, 2, 3),
            rest_days=(4, 5, 6),
            long_run_day=2,
            quality_per_week=0,
            max_long_km=24.0,
            blocked_dates=tuple(D(2026, 12, 14) + dt.timedelta(days=i) for i in range(7)),
            overrides=(pe.Override("easy", date=D(2026, 12, 9)),),
        )
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertEqual(len(plan["overrides"]["applied"]), 1)
        relaxed = _relaxed(plan)
        self.assertEqual([d for d, _t in relaxed], [["2026-12-07", "2026-12-13"]])
        self.assertIn("long_step: week ", relaxed[0][1])

    def test_a_value_over_its_limit_never_reads_as_the_limit(self):
        self.assertEqual(pe.over_text(385.4, 385.0, "min"), "385.4 min > 385.0 min")
        self.assertEqual(pe.over_text(385.04, 385.0, "min"), "385.04 min > 385.00 min")
        self.assertEqual(pe.over_text(420.0, 219.0, "min"), "420 min > 219 min")
        self.assertEqual(pe.over_text(10.04, 10.0, "km", 1), "10.04 km > 10.00 km")


class HeldLongRunIsTheLongest(unittest.TestCase):
    def test_no_long_run_is_shorter_than_its_weeks_easy_runs(self):
        # a 10K (G7) with one quality session, long runs up to 12 km and a sprint triathlon B race 22 days before
        # the A race (a bike B race until the owner's 1.2.0 decision that rule 7's hold before a B race is for
        # races with a run): rule 7 holds the long runs before and after it at 8.4 and 9.0 km, while the easy runs were 9.0 and 9.9.
        # 1.2.0 final review: such a held run is an easy run of its km and the easy runs keep theirs (the live
        # test's fix stopped the easy runs at the held km, a 10K's build weeks some 6 km lighter)
        case = GOLDEN["G7"]
        race = case["inputs"].race_date
        inputs = dataclasses.replace(
            case["inputs"],
            b_races=(pe.BRace(race - dt.timedelta(days=22), "tri_sprint"),),
            quality_per_week=1,
            max_long_km=12.0,
        )
        plan = pe.build_plan(inputs, case["snapshot"], what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        for w in plan["weeks"]:
            longs = [s["km"] for s in w["sessions"] if s["role"] == "long"]
            easy = [s["km"] for s in w["sessions"] if s["role"] == "easy"]
            if longs and easy:
                self.assertLessEqual(max(easy), max(longs), w["week"])
        relabelled = [
            x
            for x in plan["warnings"]
            if x["id"] == "b_race_capped" and "the long run is an easy run of" in x["detail"]
        ]
        self.assertGreaterEqual(len(relabelled), 2)
        days = {s["date"]: s for w in plan["weeks"] for s in w["sessions"]}
        for x in relabelled:
            self.assertEqual(days[x["dates"][0]]["role"], "easy")
            self.assertIn("(no longer than the week's easy runs); the km are not made up", x["detail"])
        self.assertNotIn(
            "the easy runs of the week stop at",
            " ".join(x["detail"] for x in plan["warnings"] if x["id"] == "b_race_capped"),
        )


class SwimRaceWeekOpeners(unittest.TestCase):
    """Live test A9: a 1.5 km swim race's week held one 2000 m swim on its Tuesday and nothing for four days, and
    warned "swims stop at 2000 m" for that one swim."""

    def _race_week(self, inputs, snap):
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        w = plan["weeks"][-1]
        self.assertEqual(w["kind"], "race")
        swims = [s for s in w["sessions"] if s.get("sport") == "swim" and s["role"] != "race"]
        mine = [x for x in plan["warnings"] if any(w["start"] <= d <= w["end"] for d in x["dates"])]
        return swims, mine

    def test_a_small_race_week_holds_two_openers_the_last_one_or_two_days_before_the_race(self):
        case = SWIM["G12"]  # a 1500 m race, a 2300 m race week
        race = case["inputs"].race_date
        swims, mine = self._race_week(case["inputs"], case["snapshot"])
        self.assertGreaterEqual(len(swims), 2)
        self.assertIn((race - D.fromisoformat(swims[-1]["date"])).days, (1, 2))
        for s in swims:
            self.assertGreaterEqual(s["m"], 700)
        self.assertNotIn("volume_capped", [x["id"] for x in mine])

    def test_a_race_week_opener_under_the_shortest_swim_is_short_reps(self):
        case = SWIM["G11"]
        inputs = dataclasses.replace(case["inputs"], distance_m=1500.0, swim_quality=0)
        swims, _mine = self._race_week(inputs, case["snapshot"])
        self.assertEqual(len(swims), 3)
        race = inputs.race_date
        self.assertEqual((race - D.fromisoformat(swims[-1]["date"])).days, 1)
        for s in swims:
            self.assertLess(s["m"], 1200)
            self.assertIn("x (100 m easy", s["structure"])

    def test_an_opener_can_be_made_easy_and_the_review_checks_take_it(self):
        import plan_review as pr

        case = SWIM["G16"] if "G16" in SWIM else MULTI["G16"]
        plan = pe.plan_answer(pe.build_plan(case["inputs"], case["snapshot"], what_if_runs=False))
        today = case["snapshot"].today
        self.assertNotIn("swim_session_min", pr.sport_patch_problems(plan, "swim", today))
        g12 = SWIM["G12"]
        week = pe.build_plan(g12["inputs"], g12["snapshot"], what_if_runs=False)["weeks"][-1]
        tech = next(s for s in week["sessions"] if s["role"] == "technique")
        edited = pe.build_plan(
            dataclasses.replace(g12["inputs"], overrides=(pe.Override("easy", key=tech["key"]),)),
            g12["snapshot"],
            what_if_runs=False,
        )
        self.assertEqual(len(edited["overrides"]["applied"]), 1, edited["overrides"])

    def test_the_capped_text_says_how_many_swims_the_week_holds(self):
        found = [
            x["detail"]
            for case in (SWIM["G12"], MULTI["G13"], MULTI["G15"])
            for x in pe.build_plan(case["inputs"], case["snapshot"], what_if_runs=False)["warnings"]
            if x["id"] == "volume_capped" and "longer than" in x["detail"]
        ]
        self.assertTrue(found)
        for text in found:
            self.assertNotIn("swims stop at", text)
            # rule 1 of the swims (1.2.0): a week its long swim holds also says what is not placed and why
            self.assertRegex(
                text,
                r"the week ends at \d+ of \d+ m \(\d+ swims?\)($|; the other \d+ m are not "
                r"placed: (under the shortest swim \(1200 m\)|no free swim day for another easy "
                r"swim|no other swim day is open for another easy swim \(the week's other "
                r"sessions, a calendar swim or a B race take \d{4}-\d\d-\d\d(, \d{4}-\d\d-\d\d)*\))$)",
            )


class AnswerSaysWhatItHolds(unittest.TestCase):
    """Live test A17: a swim plan's acwr gave days_over with no held day and no warning; a swim or bike plan's
    inputs answered the run inputs it never uses; plan_assess answered vo2max null without listing it missing."""

    def test_every_day_over_the_load_cap_is_held_or_said_to_come_from_the_recorded_load(self):
        case = SWIM["G11"]
        snap = case["snapshot"]
        # a hard recorded session today and the next 4 days blocked: no planned swim in the 7 days ending on
        # the first days after today, whose ratio the recorded load takes over the cap
        spiked = dataclasses.replace(
            snap,
            activity_load=snap.activity_load
            + (pe.ActivityLoad(snap.today, "run", pe.Seconds(3600.0), 300.0, pe.Meters(10000.0)),),
        )
        inputs = dataclasses.replace(
            case["inputs"], blocked_dates=tuple(snap.today + dt.timedelta(days=i) for i in range(1, 5))
        )
        plan = pe.build_plan(inputs, spiked, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        acwr = plan["acwr"]
        self.assertTrue(acwr["enforced"])
        unplanned = [w for w in plan["warnings"] if w["id"] == "acwr_unplanned"]
        self.assertEqual(len(unplanned), 1)
        dates = unplanned[0]["dates"]
        self.assertTrue(dates)
        self.assertFalse(set(dates) & {h["date"] for h in acwr["held"]})
        self.assertEqual(acwr["days_over"], len(acwr["held"]) + len(dates))
        self.assertIn("no planned swim in the 7 days ending on them", unplanned[0]["detail"])
        self.assertIn(dates[0] + " (", unplanned[0]["detail"])

    def test_the_golden_plans_count_no_day_over_that_nothing_names(self):
        cases = (
            [GOLDEN[k] for k in ("G1", "G5")]
            + [SWIM[k] for k in SWIM]
            + [BIKE["G9"]]
            + [MULTI[k] for k in ("G13", "G14")]
        )
        for case in cases:
            plan = pe.build_plan(case["inputs"], case["snapshot"], what_if_runs=False)
            acwr = plan["acwr"]
            if not acwr.get("enforced"):
                continue
            named = {d for w in plan["warnings"] if w["id"] in ("acwr_floor", "acwr_unplanned") for d in w["dates"]}
            self.assertGreaterEqual(len(named), acwr["days_over"], case["inputs"])

    def test_a_plan_without_runs_answers_no_run_inputs(self):
        import plan_tools as pt

        for case in (SWIM["G11"], BIKE["G9"]):
            echo = pe.build_plan(case["inputs"], case["snapshot"], what_if_runs=False)["inputs"]
            self.assertIn("long_run_day", echo)  # stored and hashed as before
            shown = pt._slim(pe.plan_answer(pe.build_plan(case["inputs"], case["snapshot"], what_if_runs=False)))[
                "inputs"
            ]
            for name in ("run_days", "long_run_day", "quality_per_week", "max_long_km", "long_share"):
                self.assertNotIn(name, shown)
            self.assertIn("rest_days", shown)
        for case in (GOLDEN["G1"], MULTI["G13"]):
            shown = pt._slim(pe.plan_answer(pe.build_plan(case["inputs"], case["snapshot"], what_if_runs=False)))[
                "inputs"
            ]
            self.assertIn("long_run_day", shown)

    def test_assess_lists_a_missing_vo2max(self):
        case = GOLDEN["G1"]
        none = dataclasses.replace(case["snapshot"], vo2max=None)
        self.assertIn("vo2max", pe.assess(case["inputs"], none)["missing"])
        given = dataclasses.replace(case["snapshot"], vo2max=52.0)
        self.assertNotIn("vo2max", pe.assess(case["inputs"], given)["missing"])


class RebuildKeepsTheStoredEdits(unittest.TestCase):
    """Live test A4/B11: plan_preview with a plan_id and new inputs built the new version from the call's inputs
    alone: the stored version's applied edits were gone, with nothing said."""

    def setUp(self):
        import json

        import plan_store as ps
        import plan_tools as pt
        import test_plan_tools as tpt

        self.json, self.tpt = json, tpt
        self.store = ps.MemoryPlanStore()
        self.store.meta[ps.META_ACCOUNT] = self.store.account_fp("123456")
        client = tpt.FakeClient()
        self.svc = pt.PlanService(lambda: client, lambda: self.store, lambda: tpt.TODAY)

    def preview(self, **kw):
        return self.json.loads(self.tpt.run(self.svc.preview(**{**self.tpt.ARGS, **kw})))

    def _stored(self, pid):
        return self.store.get_plan(self.store.account_fp("123456"), pid)["version_row"]

    def _edited(self):
        first = self.preview()
        pid = first["stored"]["plan_id"]
        long_s = next(s for w in first["weeks"] if w["kind"] == "taper" for s in w["sessions"] if s["role"] == "long")
        edit = {"kind": "cap_long", "date": long_s["date"], "km": 12.0}
        out = self.preview(plan_id=pid, overrides=self.json.dumps([edit]))
        self.assertEqual(out["overrides"]["applied"], [edit])
        return pid, edit, long_s

    def test_new_inputs_without_overrides_keep_the_stored_edits(self):
        pid, edit, long_s = self._edited()
        b_races = self.tpt.ARGS["b_races"] + ",2028-02-05:run"
        out = self.preview(plan_id=pid, b_races=b_races)
        self.assertEqual(out["stored"]["version"], 3)
        self.assertEqual(out["overrides"]["applied"], [edit])
        self.assertEqual(out["inputs"]["overrides"], [edit])
        self.assertEqual(self._stored(pid)["inputs"]["overrides"], [edit])
        self.assertEqual(next(s for w in out["weeks"] for s in w["sessions"] if s["key"] == long_s["key"])["km"], 12.0)
        self.assertNotIn("dropped", out["overrides"])

    def test_a_stored_edit_that_no_longer_fits_is_refused_and_said_so(self):
        pid, edit, long_s = self._edited()
        # long runs of at most 10 km: the cap of 12 km now raises the taper's long run, so it no longer applies
        out = self.preview(plan_id=pid, max_long_km="10")
        self.assertEqual(out["stored"]["version"], 3)
        self.assertEqual(out["overrides"]["applied"], [])
        refused = out["overrides"]["refused"]
        self.assertEqual([r["edit"] for r in refused], [edit])
        self.assertTrue(refused[0]["carried"])
        self.assertEqual(refused[0]["reason"], "no longer fits the rebuilt plan")
        self.assertTrue(refused[0]["rule"])
        warn = next(w for w in out["warnings"] if w["id"] == "overrides_not_carried")
        self.assertEqual(warn["dates"], [long_s["date"]])
        self.assertIn("1 of the 1 edits of the stored version no longer fits the rebuilt plan", warn["detail"])
        self.assertEqual(self._stored(pid)["inputs"]["overrides"], [])

    def test_given_overrides_replace_the_stored_ones_and_name_the_dropped(self):
        pid, edit, long_s = self._edited()
        easy_s = next(
            s for w in self.preview()["weeks"] if w["kind"] == "taper" for s in w["sessions"] if s["role"] == "easy"
        )
        other = {"kind": "rest", "date": easy_s["date"]}
        out = self.preview(plan_id=pid, overrides=self.json.dumps([other]))
        self.assertEqual(out["overrides"]["applied"], [other])
        self.assertEqual(out["overrides"]["dropped"], [edit])
        body = self._stored(pid)["body"]
        self.assertNotIn("dropped", body["overrides"])
        # an empty list clears them
        cleared = self.preview(plan_id=pid, overrides="[]")
        self.assertEqual(cleared["overrides"]["applied"], [])
        self.assertEqual(cleared["overrides"]["dropped"], [other])
        self.assertEqual(self._stored(pid)["inputs"]["overrides"], [])

    def test_an_edit_of_the_days_up_to_today_is_not_carried(self):
        import plan_tools as pt

        today = D(2027, 11, 24)
        prior = {
            "inputs": {
                "overrides": [
                    {"kind": "rest", "date": "2027-11-24"},
                    {"kind": "easy", "key": "20271125-run"},
                    {"kind": "cap_week_km", "week_start": "2027-11-22", "km": 30.0},
                    {"kind": "swap", "date": "2027-11-20", "date_b": "2027-11-23"},
                ]
            }
        }
        kept = pt.stored_edits(prior, today)
        self.assertEqual([o.kind for o in kept], ["easy", "cap_week_km"])
        self.assertEqual(pt.stored_edits({"inputs": {"overrides": [{"date": "x"}]}}, today), ())


if __name__ == "__main__":
    unittest.main()
