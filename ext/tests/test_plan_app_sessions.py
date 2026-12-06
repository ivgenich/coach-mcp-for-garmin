"""Session content and labels: the defects the Claude app test of release candidate 1.2.0 found (2026-11-29), each
kept as a regression test. Standard library only; fictional numbers.

1. A 10K long run of 17.7 km had a pace band whose slow edge (6:04/km, the band the marathon prediction anchors)
   made it 1:47, over the 10K's 1:45 cap: the cap read 0.70 x LT (5:57/km) instead of the band's slow edge.
2. Race-pace steps were labelled "mp" (marathon pace) in plans for other distances, and a half's race-pace
   session was the Garmin workout "Marathon pace".
3. A sprint triathlon's 750 m swim leg was shown as 0.8 km (the race block's legs_km, the race session's text,
   plan_assess).
4. Long swims had no warm-up or cool-down, and an easy swim just over 8 x 200 became 4 x 400.
5. A swim plan's week 1 had no Tuesday or Thursday swim: the athlete's club swims were on the Garmin calendar
   those days (fixed sessions the plan keeps and plans around, as documented), but the warning that dropped the
   threshold swim did not say so. It now names the calendar's swims.
6. A 10K plan with a bike B race (13 Feb) and a swim B race (31 Jan) held its long runs of 31 Jan and 7 Feb
   "around a B race": the bike race's rule 7 (5-13 days before it), correct, since a swim B race shapes no run
   (D5); the warning now names the B race it holds the long run for.
7. The speeds a plan assumed were not named in its assumptions (a sprint's race estimate said "with assumed
   speeds (transitions 5 min)").
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import unittest

import plan_dto
import plan_engine as pe
import plan_multi as pm
import plan_swim
import plan_tri
from test_plan_engine import GOLDEN
from test_plan_multi import GOLDEN as MULTI
from test_plan_swim import GOLDEN as SWIM

D = dt.date
TODAY = D(2027, 11, 24)


def _pace_s(text):
    m, s = text.split(":")
    return int(m) * 60 + int(s)


def _long_runs(plan):
    return [
        s
        for w in plan["weeks"]
        for s in w["sessions"]
        if s["role"] == "long" and s.get("sport", "run") == "run" and s.get("pace")
    ]


def _slow_edge_s(session):
    """A long run's time at its band's slow edge, as the answer shows it (km x the slower pace)."""
    return session["km"] * _pace_s(session["pace"].split("-")[1])


def _runner(weeks_km, longest_km, lt, predictions):
    return pe.Snapshot(
        today=TODAY,
        week_m=tuple(pe.Meters(k * 1000.0) for k in weeks_km),
        week_runs=(5,) * len(weeks_km),
        longest_run_8w_m=pe.Meters(longest_km * 1000.0),
        lt_speed_mps=pe.MetersPerSecond(lt),
        prediction_s=tuple(predictions),
    )


class LongRunFitsItsTimeCapAtTheSlowEdge(unittest.TestCase):
    def test_a_10k_long_run_fits_1_45_at_the_anchored_slow_edge(self):
        # LT 4:10/km (0.70 x LT is 5:57/km); a 3:30 marathon prediction anchors the long band's slow edge at 6:04/km
        snap = _runner(
            (50, 54, 52, 56, 53, 55, 54, 56),
            18.0,
            4.0,
            (("marathon", 3 * 3600 + 30 * 60), ("10k", 42 * 60 + 30), ("5k", 20 * 60 + 30)),
        )
        plan = pe.build_plan(
            pe.PlanInputs(race_date=D(2028, 2, 27), race_distance="10k", goal_time_s=42 * 60), snap, what_if_runs=False
        )
        longs = _long_runs(plan)
        self.assertTrue(longs)
        self.assertEqual({s["pace"].split("-")[1] for s in longs}, {"6:04"})
        for s in longs:
            self.assertLessEqual(_slow_edge_s(s), 6300, s)
        self.assertGreaterEqual(max(s["km"] for s in longs), 17.0)  # the cap binds (17.3 km), not a lower rule
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"])

    def test_the_run_planner_of_a_plan_of_several_sports_fits_the_cap_too(self):
        # a half with rides: LT 5:33/km, a 4:45 marathon prediction: the long band's slow edge 8:14/km, 3 h = 21.8 km
        snap = pm.sample_snapshot(
            TODAY, [58, 60, 59, 62, 60, 61, 60, 62], [3, 3, 3, 3, 3, 3, 3, 3], [0] * 8, lt_pace_s=1000.0 / 3.0
        )
        snap = dataclasses.replace(
            snap, longest_run_8w_m=pe.Meters(22000.0), prediction_s=(("marathon", 4 * 3600 + 45 * 60),)
        )
        plan = pe.build_plan(
            pe.PlanInputs(race_date=D(2028, 3, 26), race_distance="half", plan_sports=("run", "bike")),
            snap,
            what_if_runs=False,
        )
        longs = _long_runs(plan)
        self.assertTrue(longs)
        for s in longs:
            self.assertLessEqual(_slow_edge_s(s), 10800, s)
        self.assertGreaterEqual(max(s["km"] for s in longs), 21.0)

    def test_the_cap_is_never_looser_than_0_70_x_lt(self):
        # a band faster than 0.70 x LT keeps the 0.70 x LT cap (the golden plans that fit keep their long runs)
        paces = pe.Paces(pe.MetersPerSecond(4.0), None, pe.RULES, anchored={"long": (3.0, 3.3)})
        self.assertAlmostEqual(float(pe.long_time_cap(paces, pe.RULES)), 10800 * 4.0 * 0.70, delta=1.0)
        self.assertIsNone(pe.long_time_cap(pe.Paces(None, None, pe.RULES), pe.RULES))

    def test_a_slower_band_from_plan_review_a4_shortens_the_long_run_to_the_cap(self):
        # plan_review A4 (easy_band_slowdown) shows the long band 5% slower and kept the long run's km: the 10K's
        # 17.3 km at the slower slow edge (6:23/km) was 1:50, over 1:45. The rebuild caps it at that edge.
        snap = _runner(
            (50, 54, 52, 56, 53, 55, 54, 56),
            18.0,
            4.0,
            (("marathon", 3 * 3600 + 30 * 60), ("10k", 42 * 60 + 30), ("5k", 20 * 60 + 30)),
        )
        inputs = pe.PlanInputs(race_date=D(2028, 2, 27), race_distance="10k", goal_time_s=42 * 60)
        plain = _long_runs(pe.build_plan(inputs, snap, what_if_runs=False))
        plan = pe.build_plan(dataclasses.replace(inputs, easy_band_slowdown=0.05), snap, what_if_runs=False)
        longs = _long_runs(plan)
        self.assertEqual({s["pace"].split("-")[1] for s in longs}, {"6:23"})
        for s in longs:
            self.assertLessEqual(_slow_edge_s(s), 6300, s)
        self.assertLess(max(s["km"] for s in longs), max(s["km"] for s in plain))
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"])


def _golden(name):
    return pe.build_plan(GOLDEN[name]["inputs"], GOLDEN[name]["snapshot"], what_if_runs=False)


def _sessions(plan):
    return [s for w in plan["weeks"] for s in w["sessions"]]


class RacePaceIsNamedForTheRace(unittest.TestCase):
    def test_no_marathon_pace_label_outside_a_marathon(self):
        for name in ("G2", "G3", "G6", "G7", "G8"):
            with self.subTest(plan=name):
                runs = _sessions(_golden(name))
                self.assertFalse([s["structure"] for s in runs if " mp" in s["structure"]])
                race = next(s for s in runs if s["role"] == "race")
                self.assertRegex(race["structure"], r"^\d+\.\d km race pace at \d:\d\d-\d:\d\d/km$")
        self.assertEqual(
            next(s for s in _sessions(_golden("G7")) if s["role"] == "race")["structure"],
            "10.0 km race pace at 4:32-4:40/km",
        )

    def test_a_half_race_pace_session_is_named_race_pace_and_a_marathon_keeps_its_name(self):
        half = next(s for s in _sessions(_golden("G3")) if s["role"] == "mp")
        self.assertIn("km race pace at", half["structure"])
        self.assertEqual(plan_dto.workout_dto(half)["workoutName"], "Coach Race pace")
        marathon = next(s for s in _sessions(_golden("G1")) if s["role"] == "mp")
        self.assertIn("km mp at", marathon["structure"])
        self.assertEqual(plan_dto.workout_dto(marathon)["workoutName"], "Coach Marathon pace")
        self.assertTrue(
            next(s for s in _sessions(_golden("G1")) if s["role"] == "race")["structure"].startswith("42.2 km mp at ")
        )

    def test_a_triathlon_run_names_the_standalone_band_it_runs_at(self):
        # release review RL-3: a 70.3's taper session read "5.0 km race pace" at the standalone half's band, about
        # 1 min/km faster than the run the plan's own race_estimate assumes off the bike. The band is named by the
        # standalone race whose pace it is; a full's run too (1.2.0 live test: its "mp" read as the triathlon's own
        # marathon pace, at the standalone marathon's band)
        # G15 swims on Tuesday and Thursday too: on its own swim days (Wednesday, Friday, Sunday) the long swim takes
        # Wednesday, and with the weekend's long ride and long run (D-hard: no third hard day in a row) the week
        # holds the quality ride alone, its taper no run quality session
        for name, band, workout, kw in (
            ("G14", "half-marathon pace", "Coach Half-marathon pace", {}),
            ("G15", "standalone marathon pace", "Coach Standalone marathon pace", {"swim_days": (1, 3, 5, 6)}),
        ):
            with self.subTest(plan=name):
                case = MULTI[name]
                plan = pe.plan_answer(
                    pe.build_plan(dataclasses.replace(case["inputs"], **kw), case["snapshot"], what_if_runs=False)
                )
                mp = next(s for s in _sessions(plan) if s["role"] == "mp" and s.get("sport") is None)
                self.assertIn(f"5.0 km {band}", mp["structure"])
                self.assertNotIn("race pace", mp["structure"])
                self.assertNotIn(" mp", mp["structure"])
                self.assertEqual(plan_dto.workout_dto(mp)["workoutName"], workout)
        self.assertEqual(
            [
                pe.leg_pace_label(pe.PlanInputs(race_date=D(2028, 5, 21), race_distance="custom", distance_m=m))
                for m in (5000.0, 10000.0, 15000.0)
            ],
            ["5K pace", "10K pace", "standalone race pace"],
        )

    def test_a_full_without_a_goal_cites_no_corrected_goal(self):
        # 1.2.0 live test: a full's mp_below_band said "MP sessions at ... (the corrected goal H:MM:SS)"
        # with no goal given: the sessions are a standalone marathon's pace, and the pace is Garmin's prediction
        case = MULTI["G15"]
        snap = dataclasses.replace(case["snapshot"], prediction_s=(("marathon", 4 * 3600 + 1800),))
        plan = pe.plan_answer(pe.build_plan(case["inputs"], snap, what_if_runs=False))
        below = next(w["detail"] for w in plan["warnings"] if w["id"] == "mp_below_band")
        self.assertNotIn("corrected goal", below)
        self.assertTrue(below.startswith("Standalone marathon pace sessions (not the triathlon's run pace) at "), below)
        self.assertIn("(Garmin's prediction 4:30:00)", below)

    def test_a_marathon_without_a_goal_names_where_its_pace_comes_from(self):
        snap = _runner([50, 52, 48, 55, 50, 53, 49, 54], 26.0, 4.0, (("marathon", 4 * 3600 + 1800),))
        plan = pe.plan_answer(pe.build_plan(pe.PlanInputs(race_date=D(2028, 3, 19)), snap, what_if_runs=False))
        below = next(w["detail"] for w in plan["warnings"] if w["id"] == "mp_below_band")
        self.assertNotIn("corrected goal", below)
        self.assertIn("(Garmin's prediction 4:30:00)", below)
        lt = pe.corrected_source(
            pe.PlanInputs(race_date=D(2028, 3, 19)),
            dataclasses.replace(snap, prediction_s=(("marathon", 3 * 3600),)),
            pe.RULES,
            11400,
        )
        self.assertEqual(lt, "0.93 x the lactate threshold speed (3:10:00)")


class SwimLegsInMetres(unittest.TestCase):
    def test_a_sprint_shows_its_750_m_swim(self):
        case = MULTI["G13"]
        plan = pe.plan_answer(pe.build_plan(case["inputs"], case["snapshot"], what_if_runs=False))
        self.assertEqual(plan["race"]["legs"], {"swim_m": 750, "bike_km": 20.0, "run_km": 5.0})
        self.assertNotIn("legs_km", plan["race"])
        race = next(s for s in _sessions(plan) if s["role"] == "race")
        self.assertEqual(race["structure"], "triathlon: swim 750 m, bike 20.0 km, run 5.0 km")
        assessed = pm.assess_combined(case["inputs"], case["snapshot"])
        self.assertEqual(assessed["race"]["legs"]["swim_m"], 750)

    def test_custom_legs_keep_their_metres(self):
        legs = pe.PlanInputs(
            race_date=D(2028, 5, 21), sport="tri", race_distance="custom", legs_m=(1250.0, 30000.0, 7500.0)
        )
        self.assertEqual(plan_tri.legs_text(pm.tri_legs(legs)), "swim 1250 m, bike 30.0 km, run 7.5 km")


POOL_25 = plan_swim.SwimSetup(pool_length_m=25.0, threshold_mps=None, threshold_source=None, mean_mps=None)


def _leaf_sets(steps):
    """(kind, metres, times) of each distance step, a repeat's children with its times."""
    out = []
    for st in steps:
        if st.kind == "repeat":
            out += [(c.kind, c.value, st.times) for c in st.children if c.end == "distance"]
        elif st.end == "distance":
            out.append((st.kind, st.value, 1))
    return out


class SwimLibrary(unittest.TestCase):
    def test_a_long_swim_has_a_warm_up_and_a_cool_down_and_keeps_its_metres(self):
        steps = plan_swim.long_steps(3400.0, POOL_25)
        self.assertEqual(
            [(st.kind, st.band, st.value) for st in steps],
            [("warmup", "easy", 400.0), ("interval", "long", 2800.0), ("cooldown", "easy", 200.0)],
        )
        for size in range(1500, 4300, 100):
            with self.subTest(size=size):
                steps = plan_swim.long_steps(float(size), POOL_25)
                self.assertEqual([st.kind for st in steps], ["warmup", "interval", "cooldown"])
                self.assertEqual(plan_swim.session_m(steps), float(size))

    def test_an_easy_swim_is_200s_unless_it_is_big(self):
        for size in (2300, 2400, 2500):  # the app test's 4 x 400 swims: 8 x 200 now
            with self.subTest(size=size):
                sets = _leaf_sets(plan_swim.easy_steps(float(size), POOL_25, pe.RULES))
                self.assertIn(("interval", 200.0, 8), sets)
        self.assertIn(("interval", 400.0, 5), _leaf_sets(plan_swim.easy_steps(2700.0, POOL_25, pe.RULES)))
        for size in range(1200, 4300, 100):
            steps = plan_swim.easy_steps(float(size), POOL_25, pe.RULES)
            if steps is None:
                continue
            with self.subTest(size=size):
                self.assertEqual(plan_swim.session_m(steps), float(size))
                reps = [(m, n) for kind, m, n in _leaf_sets(steps) if kind == "interval" and n > 1]
                self.assertTrue(all(4 <= n <= 8 for _m, n in reps), reps)
                self.assertTrue(all(n >= 5 for m, n in reps if m == 400.0), reps)

    def test_every_long_swim_of_a_plan_has_its_warm_up_and_cool_down(self):
        plan = pe.build_plan(SWIM["G11"]["inputs"], SWIM["G11"]["snapshot"], what_if_runs=False)
        longs = [s for s in _sessions(plan) if s["role"] == "long"]
        self.assertTrue(longs)
        for s in longs:
            self.assertEqual([st["type"] for st in s["steps"]], ["warmup", "interval", "cooldown"], s["structure"])
            self.assertEqual(sum(st["distance_m"] for st in s["steps"]), s["m"])
        self.assertFalse(
            [s["structure"] for s in _sessions(plan) if s["role"] == "easy" and "4 x (400" in s["structure"]]
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"])


class CalendarSwimsTakeTheirDays(unittest.TestCase):
    def test_week_1_swims_keep_off_the_calendar_swims_and_the_warning_says_so(self):
        case = SWIM["G11"]
        week1 = pe.week1_start(case["snapshot"].today)
        tue, thu = week1 + dt.timedelta(days=1), week1 + dt.timedelta(days=3)
        snap = dataclasses.replace(
            case["snapshot"],
            fixed=(
                pe.FixedSession(tue, "swim", hard=False, minutes=70.0),
                pe.FixedSession(thu, "swim", hard=True, minutes=70.0),
            ),
        )
        plan = pe.build_plan(case["inputs"], snap, what_if_runs=False)
        days = {s["date"] for s in plan["weeks"][1]["sessions"]}
        self.assertFalse(days & {tue.isoformat(), thu.isoformat()})
        # D-cal (1.2.0 app test 1.5): the hard calendar swim is the week's threshold swim, said as such (before, the
        # plan looked for a day for its own threshold swim and said swim_quality_dropped)
        said = [w for w in plan["warnings"] if w["id"] == "calendar_quality" and w["dates"] == [thu.isoformat()]]
        self.assertTrue(said)
        self.assertIn(
            f"the hard swim on the calendar on {thu.isoformat()} counts as one of this week's quality",
            said[0]["detail"],
        )
        self.assertFalse(
            [w for w in plan["warnings"] if w["id"] == "swim_quality_dropped" and w["dates"] == [week1.isoformat()]]
        )
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"])


class BRaceCapNamesItsRace(unittest.TestCase):
    def _plan(self, b_races):
        case = GOLDEN["G7"]
        return pe.build_plan(dataclasses.replace(case["inputs"], b_races=b_races), case["snapshot"], what_if_runs=False)

    def test_a_swim_b_race_never_holds_a_long_run_and_the_bike_race_is_named(self):
        bike, swim = pe.BRace(D(2028, 2, 6), "bike"), pe.BRace(D(2028, 1, 23), "swim")
        both = self._plan((bike, swim))
        for w in [w for w in both["warnings"] if w["id"] == "b_race_capped"]:
            self.assertIn("bike B race on 2028-02-06", w["detail"])
            self.assertNotIn("swim", w["detail"])
            # owner decision for 1.2.0: a bike B race holds no long run in the 5-13 days before it (rule 7's
            # hold protects the run of a race that has one)
            self.assertNotIn("days before", w["detail"])
        self.assertEqual(_long_runs(both)[8]["date"], "2028-01-30")  # 7 days before the bike B race
        self.assertEqual(_long_runs(both)[8]["km"], _long_runs(self._plan(()))[8]["km"])
        run = self._plan((pe.BRace(D(2028, 2, 6), "run"), swim))
        before = [w for w in run["warnings"] if w["id"] == "b_race_capped" and "days before" in w["detail"]]
        self.assertTrue(before)
        for w in before:
            days = (D(2028, 2, 6) - D.fromisoformat(w["dates"][0])).days
            self.assertTrue(5 <= days <= 13)
            self.assertIn(f", {days} days before the run B race on 2028-02-06", w["detail"])
            self.assertNotIn("swim", w["detail"])
        # the swim B race alone shapes no run: the long runs are the plan's without a B race
        alone, none = self._plan((swim,)), self._plan(())
        self.assertNotIn("b_race_capped", [w["id"] for w in alone["warnings"]])
        self.assertIn("b_race_other_sport", [w["id"] for w in alone["warnings"]])
        self.assertEqual(
            [(s["date"], s["km"]) for s in _long_runs(alone)], [(s["date"], s["km"]) for s in _long_runs(none)]
        )


def _assumption(plan, name):
    return next((a["detail"] for a in plan["assumptions"] if a["id"] == name), None)


class AssumedSpeedsAreNamed(unittest.TestCase):
    def test_the_race_estimate_names_every_speed_and_its_source(self):
        case = MULTI["G13"]
        plan = pe.build_plan(case["inputs"], case["snapshot"], what_if_runs=False)
        self.assertEqual(
            _assumption(plan, "race_estimate"),
            "the race takes about 1:33:11: swim 2:00/100 m, bike 27.0 km/h and run 5:45/km from the "
            "recent activities; transitions 5 min assumed",
        )
        self.assertIsNone(_assumption(plan, "brick_pace_assumed"))
        self.assertIsNone(_assumption(plan, "swim_speed_assumed"))

    def test_fallback_speeds_are_named(self):
        case = MULTI["G13"]
        bare = dataclasses.replace(case["snapshot"], activity_load=(), swims=(), lt_speed_mps=None)
        plan = pe.build_plan(case["inputs"], bare, what_if_runs=False)
        self.assertEqual(
            _assumption(plan, "race_estimate"),
            "the race takes about 1:31:40: swim 2:10/100 m, bike 28.8 km/h and run 5:45/km assumed, with "
            "no recorded activity of the sport; transitions 5 min assumed",
        )
        self.assertIn("2:23/100 m, an assumed pace", _assumption(plan, "swim_speed_assumed"))
        self.assertIn("6:40/km, an assumed pace", _assumption(plan, "brick_pace_assumed"))

    def test_a_mixed_estimate_names_both(self):
        est = plan_tri.race_estimate(plan_tri.preset("olympic").legs, 110.0, None, pe.MetersPerSecond(1000.0 / 300))
        self.assertEqual(
            plan_tri.estimate_text(plan_tri.preset("olympic").legs, est),
            "the race takes about 2:45:50: swim 1:50/100 m and run 5:00/km from the recent activities; "
            "bike 28.8 km/h assumed, with no recorded activity of the sport; transitions 5 min assumed",
        )


if __name__ == "__main__":
    unittest.main()
