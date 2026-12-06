"""The verifiers' review of the owner's live test of the 1.2.0 release candidate: the defects it found after the
live-test fixes. Standard library only; the athletes are fictional (sample_snapshot), shaped like the findings."""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
import unittest

import plan_engine as pe
import plan_multi as pm
import plan_tools as pt

D = dt.date
TODAY = D(2027, 11, 24)


def _tri(preset, race, snap, **kw):
    return pe.plan_answer(
        pe.build_plan(
            pe.PlanInputs(race_date=race, sport="tri", race_distance=preset, tri_preset=preset, **kw),
            snap,
            what_if_runs=False,
        )
    )


class PeakCappedDatedWhereTheCeilingHolds(unittest.TestCase):
    """V2-3: with a triathlon's ramp, peak_capped was dated at the first week growth alone would pass the
    ceiling, months before the ramp let a week reach it, so it said "held at X" on weeks planned well under X."""

    SNAP = pm.sample_snapshot(
        TODAY, [30, 32, 29, 31, 30, 32, 31, 30], [3.0, 3.5, 3.0, 3.2, 3.0, 3.4, 3.1, 3.2], [4000] * 8, swim_pace_s=120.0
    )

    def test_the_dated_week_targets_the_held_value(self):
        for preset, race in (("70.3", D(2028, 6, 4)), ("full", D(2028, 7, 2))):
            plan = _tri(preset, race, self.SNAP)
            weeks = {w["start"]: w for w in plan["weeks"]}
            capped = [x for x in plan["warnings"] if x["id"] == "peak_capped"]
            self.assertTrue(capped)
            for x in capped:
                with self.subTest(preset=preset, detail=x["detail"][:40]):
                    held = float(re.search(r"held at ([0-9.]+)", x["detail"]).group(1))
                    w = weeks[x["dates"][0]]
                    sport = "run" if "weekly km" in x["detail"] else "bike" if "ride" in x["detail"] else "swim"
                    target = w["target_km"] if sport == "run" else w["sports"][sport]["target"]
                    self.assertEqual(target, held, (w["week"], target))
                    earlier = [v for v in plan["weeks"] if v["kind"] == "normal" and v["start"] < w["start"]]
                    self.assertTrue(
                        all(
                            (v["target_km"] if sport == "run" else v["sports"][sport]["target"]) < held for v in earlier
                        )
                    )


class LegPeakCheckHeldByThePresetShare(unittest.TestCase):
    """V1: a 70.3 whose swim the preset's share holds at the start (4000 m) was "ambitious" only because its swim
    peak check asked 2.5 x the 1.9 km leg (4750 m), which its own cap never lets a week reach."""

    RUN_KM = [40, 42, 38, 44, 40, 43, 41, 42]
    BIKE_H = [4, 4.5, 4, 5, 4, 4.5, 4, 4.5]

    def _peak_m(self, plan):
        return next(c for c in plan["feasibility"]["checks"] if c["id"] == "peak_m" and c.get("sport") == "swim")

    def test_a_share_held_swim_is_checked_against_its_ceiling(self):
        snap = pm.sample_snapshot(TODAY, self.RUN_KM, self.BIKE_H, [4030] * 8, swim_pace_s=200.0)
        plan = _tri("70.3", D(2028, 6, 4), snap)
        c = self._peak_m(plan)
        self.assertEqual((c["ok"], c["value"], c["limit"]), (True, 4000, 4000), c)
        self.assertIn("by the 70.3 preset's swim share of its peak week", c["detail"])
        self.assertIn("under the leg's 4750 m", c["detail"])
        self.assertTrue(any(x["id"] == "peak_capped" and "swim" in x["detail"] for x in plan["warnings"]))

    def test_a_history_held_swim_keeps_the_legs_limit(self):
        snap = pm.sample_snapshot(TODAY, self.RUN_KM, self.BIKE_H, [3000] * 8, swim_pace_s=100.0)
        c = self._peak_m(_tri("70.3", D(2028, 6, 4), snap))
        self.assertEqual((c["ok"], c["limit"]), (False, 4750), c)
        self.assertNotIn("detail", c)


class AcwrUnplannedNamesEverySource(unittest.TestCase):
    """V2-1: acwr_unplanned put the ratio down to "the recorded load alone", while on future days it can come
    from the Garmin calendar's sessions or a B race's modelled load."""

    def test_the_text_names_the_calendar_and_b_races(self):
        w = pe.acwr_unplanned_warning([(D(2027, 1, 18), 2.34)], [], 1.3, "run")
        self.assertIsNotNone(w)
        self.assertNotIn("alone", w["detail"])
        self.assertIn(
            "the recorded load, the Garmin calendar's sessions or a B race's modelled load take it there", w["detail"]
        )
        self.assertTrue(w["detail"].endswith(": 2027-01-18 (2.34)"), w["detail"])


class RaceDayEditsInAPlanOfSeveralSports(unittest.TestCase):
    """V2-2: in a plan of several sports, an edit naming the race only by its day was refused as unknown_session
    (the live test's A13 fix covered the race's key only)."""

    def test_easy_and_cap_long_on_the_race_day_are_race_sessions(self):
        race = D(2027, 4, 18)
        snap = pm.sample_snapshot(D(2026, 11, 25), [30] * 8, [4] * 8, [3000] * 8)
        for name, kw in (
            ("tri", dict(sport="tri", race_distance="olympic", tri_preset="olympic")),
            ("run+swim", dict(race_distance="10k", plan_sports=("run", "swim"))),
        ):
            for o in (
                pe.Override("easy", date=race),
                pe.Override("cap_long", date=race, km=5.0),
                pe.Override("cap_km", date=race, km=5.0),
            ):
                with self.subTest(plan=name, kind=o.kind):
                    plan = pe.build_plan(pe.PlanInputs(race_date=race, overrides=(o,), **kw), snap, what_if_runs=False)
                    refused = plan["overrides"]["refused"]
                    self.assertEqual([(r["rule"], r["value"]) for r in refused], [("race_session", "2027-04-18")])


class NoLongShortOfRaceWithoutANormalWeek(unittest.TestCase):
    """V2-5: a sprint 10 days out (week 0 and the race week) warned long_short_of_race that its longest sessions
    were "none", blaming the long-session share and the weekly caps, while the plan has no build week at all."""

    def test_no_normal_week_says_nothing_about_long_sessions(self):
        snap = pm.sample_snapshot(D(2026, 11, 25), [30] * 8, [4] * 8, [3000] * 8)
        plan = _tri("sprint", D(2026, 12, 5), snap)
        self.assertFalse([w for w in plan["weeks"] if w["kind"] == "normal"])
        self.assertFalse([x for x in plan["warnings"] if x["id"] == "long_short_of_race"], plan["warnings"])


class DefaultSwimDaysKeepTheRestDaysRunDaysImply(unittest.TestCase):
    """V2-4: the live test's A2 fix left the swims' default days out of the rest days not given, so a triathlete
    giving only run_days lost every rest day run_days used to imply (swims Tue/Thu/Sat/Sun), with nothing said."""

    TODAY = D(2026, 11, 30)

    def _inputs(self, **kw):
        return pt.plan_inputs(self.TODAY, "2027-05-02", **kw)

    def test_run_days_alone_still_imply_rest_days(self):
        i = self._inputs(sport="tri", tri_preset="olympic", race_distance="olympic", run_days="mon,tue,wed,thu,fri")
        self.assertEqual(i.rest_days, (5, 6))
        i = self._inputs(
            sport="tri", tri_preset="olympic", race_distance="olympic", run_days="mon,wed,fri", bike_days="tue,sat"
        )
        self.assertEqual(i.rest_days, (3, 6))

    def test_default_swim_days_stay_out_of_the_rest_days_while_one_remains(self):
        i = self._inputs(race_distance="10k", plan_sports="run,swim", run_days="mon,wed,sat")
        self.assertEqual(i.rest_days, (4,))

    def test_given_swim_days_are_never_rest_days(self):
        i = self._inputs(
            race_distance="10k", plan_sports="run,swim", run_days="tue,thu,sat,sun", swim_days="mon,wed,fri"
        )
        self.assertEqual(i.rest_days, ())

    def test_default_swims_with_no_day_left_still_get_their_days(self):
        # the run days imply Tue, Thu, Sat and Sun as rest days, every default swim day: the swims keep them
        i = self._inputs(race_distance="10k", plan_sports="run,swim", run_days="mon,wed,fri")
        self.assertEqual((i.rest_days, i.swim_days), ((), (1, 3, 5, 6)))


class TextNits(unittest.TestCase):
    """V1 text nits: goal_beyond_feasible named two accepted paces in one sentence for a goal out of reach, and
    overrides_not_carried said "2 of the 3 edits ... no longer fits ... and are not"."""

    def test_an_out_of_reach_goal_names_one_pace(self):
        from test_plan_engine import _snap

        snap = _snap(TODAY, (40, 42, 38, 44, 41, 43, 40, 44), 14.0, lt=4.2, predictions=(("5k", 20 * 60 + 15),))
        plan = pe.build_plan(
            pe.PlanInputs(race_date=D(2028, 2, 13), race_distance="5k", goal_time_s=17 * 60), snap, what_if_runs=False
        )
        self.assertEqual(plan["feasibility"]["corrected_goal"], "0:20:00")  # app test 8g: 0:21:00 before
        text = next(w["detail"] for w in plan["warnings"] if w["id"] == "goal_beyond_feasible")
        self.assertEqual(
            text,
            "goal pace 3:24/km is out of reach (a goal check fails): 5K race-pace steps use the "
            "corrected goal 0:20:00 (4:00/km)",
        )

    def test_overrides_not_carried_agrees_in_number(self):
        carried = [{"kind": "rest", "date": "2028-01-0%d" % d} for d in (3, 4, 5)]

        def said(lost):
            answer = {"overrides": {"refused": [{"edit": e, "rule": "x"} for e in lost]}, "warnings": []}
            pt._carried_answer(answer, carried, [])
            return next(w["detail"] for w in answer["warnings"] if w["id"] == "overrides_not_carried")

        self.assertIn(
            "2 of the 3 edits of the stored version no longer fit the rebuilt plan and are not", said(carried[:2])
        )
        self.assertIn(
            "1 of the 3 edits of the stored version no longer fits the rebuilt plan and is not", said(carried[:1])
        )


class RampedRideWeekShortOfItsTargetSaysSo(unittest.TestCase):
    """V1: in a 70.3's ramped build weeks the long ride (at the preset's longest) and the quality ride left a
    leftover under one 45-minute easy ride, so the rides ended up to 14% under target week after week; rule 2
    counts such a leftover as ridden, and no warning said so."""

    SNAP = dataclasses.replace(
        pm.sample_snapshot(TODAY, [40] * 8, [4.5] * 8, [4300] * 8, swim_pace_s=120.0),
        longest_ride_8w_s=pe.Seconds(3.5 * 3600),
    )

    def test_every_ride_week_over_ten_percent_short_is_said(self):
        plan = _tri("70.3", D(2028, 6, 4), self.SNAP)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        said = {d for x in plan["warnings"] if x["id"] == "volume_capped" for d in x["dates"]}
        short = [
            w
            for w in plan["weeks"]
            if w["kind"] == "normal" and w["sports"]["bike"]["planned"] < 0.9 * w["sports"]["bike"]["target"]
        ]
        self.assertTrue(short)
        self.assertEqual([w["start"] for w in short if w["start"] not in said], [])
        w = short[0]
        text = next(
            x["detail"]
            for x in plan["warnings"]
            if x["id"] == "volume_capped" and x["dates"] == [w["start"]] and "the rides stop" in x["detail"]
        )
        b = w["sports"]["bike"]
        self.assertTrue(
            text.startswith(
                f"week {w['week']}: the rides stop at {b['planned']} of {b['target']} min: "
                f"the long ride ({b['long']} min) and 1 quality ride ("
            ),
            text,
        )
        self.assertTrue(text.endswith("under one 45-minute easy ride, so the week has no easy ride"), text)


class HeldLongRunCostsOnlyItsCut(unittest.TestCase):
    """V1 (live test A5's cost): the live test's fix stopped a week's easy runs at the km rule 7 held its long run
    at, so a 10K lost several km in each held build week before a bike B race. The held run is an easy run of
    its km now and the easy runs keep theirs (a sprint triathlon B race here: since the owner's 1.2.0 decision
    rule 7 holds no long run before a bike B race)."""

    def test_the_easy_runs_keep_their_km_beside_a_held_run(self):
        from test_plan_engine import GOLDEN

        case = GOLDEN["G7"]
        race = case["inputs"].race_date
        inputs = dataclasses.replace(
            case["inputs"],
            b_races=(pe.BRace(race - dt.timedelta(days=22), "tri_sprint"),),
            quality_per_week=1,
            max_long_km=12.0,
        )
        plan = pe.build_plan(inputs, case["snapshot"], what_if_runs=False)
        held = [
            x["dates"][0]
            for x in plan["warnings"]
            if x["id"] == "b_race_capped" and ("held at" in x["detail"] or "easy run of" in x["detail"])
        ]
        self.assertTrue(held)
        roomy = 0
        for w in plan["weeks"]:
            run = next((s for s in w["sessions"] if s["date"] in held and s["role"] in ("long", "easy")), None)
            if run is None:
                continue
            others = [s["km"] for s in w["sessions"] if s["role"] == "easy" and s is not run]
            roomy += bool(others) and max(others) > run["km"]
            self.assertEqual(run["role"], "easy" if others and max(others) > run["km"] else "long")
        self.assertGreaterEqual(roomy, 1)


if __name__ == "__main__":
    unittest.main()


class HeldWeekWithNoLongRunIsNoMissingLongRun(unittest.TestCase):
    """The rule 7 relabel above leaves a week rule 7 holds with no long run (its held run is an easy run), and the
    long_cap invariant counted that week as one owing a long run: a 5K 10 days after a full-distance triathlon
    B race, whose one normal week before the race rule 7 holds, failed "no long run in any normal week 14 or more days before
    the race". Such a week is not clean for that count."""

    def test_a_short_plan_whose_only_normal_week_is_held(self):
        inputs = pe.PlanInputs(
            race_date=D(2026, 12, 21),
            race_distance="5k",
            b_races=(pe.BRace(D(2026, 12, 11), "tri_full"),),
            run_days=(0, 1, 2),
            rest_days=(3, 4, 5, 6),
            long_run_day=0,
            quality_per_week=0,
            max_long_km=6.0,
            long_share=0.5,
        )
        snap = pe.Snapshot(
            today=D(2026, 11, 25),
            week_m=tuple(pe.Meters(m) for m in (8000.0,) * 7 + (12297.0,)),
            week_runs=(4,) * 8,
            longest_run_8w_m=pe.Meters(5715.0),
            lt_speed_mps=None,
            prediction_s=(("marathon", 13200), ("half", 6300)),
        )
        plan = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])


class LongStepCountsFromTheLongRunAsBuilt(unittest.TestCase):
    """The test helper long_step_problems took a long run an edit capped (cap_long to 6 km) as the step's reference,
    so the next unheld long run (10.8 km after a B race) read as a step over 6 + 2 km, while rule 3 steps from the
    long run as built, which the answer does not show (nor for a week cap_week_km takes to 0 km). As for
    override_relaxed, the long run after a week an edit touched is not checked and the step resumes from it."""

    def test_a_capped_long_run_does_not_reset_the_step(self):
        from test_plan_engine import long_step_problems

        inputs = pe.PlanInputs(
            race_date=D(2027, 2, 15),
            race_distance="marathon",
            b_races=(pe.BRace(D(2027, 1, 18), "tri_half"),),
            run_days=(0, 1, 2, 3),
            rest_days=(4, 5, 6),
            long_run_day=0,
            quality_per_week=0,
            max_long_km=24.0,
            long_share=0.5,
            overrides=(pe.Override("cap_long", date=D(2027, 1, 4), km=6.0),),
        )
        snap = pe.Snapshot(
            today=D(2026, 11, 25),
            week_m=tuple(pe.Meters(m) for m in (8000.0,) * 7 + (50344.0,)),
            week_runs=(4,) * 8,
            longest_run_8w_m=pe.Meters(5000.0),
            lt_speed_mps=None,
            prediction_s=(("marathon", 13200), ("half", 6300)),
        )
        plan = pe.plan_answer(pe.build_plan(inputs, snap, what_if_runs=False))
        self.assertEqual(len(plan["overrides"]["applied"]), 1)
        self.assertEqual(long_step_problems(plan), [])

    def test_a_week_capped_to_nothing_does_not_lower_the_step(self):
        from test_plan_engine import long_step_problems

        inputs = pe.PlanInputs(
            race_date=D(2027, 2, 1),
            race_distance="marathon",
            b_races=(pe.BRace(D(2026, 12, 28), "tri_half"),),
            run_days=(0, 1, 2, 3, 4),
            rest_days=(5, 6),
            long_run_day=0,
            quality_per_week=0,
            max_long_km=24.0,
            long_share=0.5,
            overrides=(pe.Override("cap_week_km", week_start=D(2026, 12, 14), km=0.0),),
        )
        snap = pe.Snapshot(
            today=D(2026, 11, 25),
            week_m=tuple(pe.Meters(m) for m in (8000.0,) * 7 + (70947.0,)),
            week_runs=(4,) * 8,
            longest_run_8w_m=pe.Meters(5000.0),
            lt_speed_mps=None,
            prediction_s=(("marathon", 13200), ("half", 6300)),
        )
        plan = pe.plan_answer(pe.build_plan(inputs, snap, what_if_runs=False))
        self.assertEqual(len(plan["overrides"]["applied"]), 1)
        self.assertEqual(long_step_problems(plan), [])
