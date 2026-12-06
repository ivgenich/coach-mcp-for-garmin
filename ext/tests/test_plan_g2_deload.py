"""A plan of runs: no easy or strides run of a week is longer than its long run, and a week whose easy runs are
merged into fewer runs (each would be under the easy minimum) says so (plan rules v7, 1.2.4).

Since the threshold-deload fix (rules v7) golden G2's base deload (week 4, 15.2 km on three run days) was a
7.6 km strides run and a 7.5 km long run: the strides run longer than the long run, and nothing said that the
third run day had no run (two easy runs of 3.8 km would be under easy_min_km 4.0). A plan of several sports
already had both (plan_engine._cap_at_long_run and plan_multi.fewer_run_days). Now the long run takes the excess
within its own caps (else the excess stays and easy_longer_than_long says so), and fewer_run_days names such
weeks in a plan of runs too.

The same two rules hold for a run planned on a week layout that is no triathlon's: a fitness plan's (golden G17,
whose weeks 1 and 4 had a strides run 0.1-0.2 km longer than the long run and said nothing) and a run beside
another sport's race. A triathlon's run keeps its own one fewer_run_days, never two, which names the weeks the
easy minimum merges too.

Run: `cd ext && python3 -m unittest discover -s tests -t tests -p test_plan_g2_deload.py`
"""

from __future__ import annotations

import datetime as dt
import unittest

import plan_engine as pe
import plan_multi as pm
import test_plan_engine as tpe
import test_plan_fitness as tpf
import test_plan_multi as tpm

D = dt.date


def answer(name, golden=tpe.GOLDEN):
    case = golden[name]
    return pe.plan_answer(pe.build_plan(case["inputs"], case["snapshot"]))


def said_of(plan, wid):
    return [x for x in plan["warnings"] if x["id"] == wid]


def runs(week):
    return [s for s in week["sessions"] if s.get("sport", "run") == "run" and s["role"] not in ("race", "b_race")]


class G2BaseDeload(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan = answer("G2")
        cls.week4 = next(w for w in cls.plan["weeks"] if w["week"] == 4)

    def test_no_easy_or_strides_run_is_longer_than_the_long_run(self):
        week = runs(self.week4)
        long_km = max(s["km"] for s in week if s["role"] == "long")
        for s in week:
            if s["role"] in ("easy", "strides"):
                self.assertLessEqual(s["km"], long_km, (s, long_km))

    def test_the_week_keeps_its_km(self):
        # the long run takes what the strides run had over it: the week's km do not drop
        self.assertEqual(self.week4["planned_km"], 15.1)
        self.assertEqual(sorted((s["role"], s["km"]) for s in runs(self.week4)), [("long", 7.6), ("strides", 7.5)])

    def test_fewer_run_days_names_week_4(self):
        said = [x for x in self.plan["warnings"] if x["id"] == "fewer_run_days"]
        self.assertEqual(len(said), 1, said)
        self.assertIn(self.week4["start"], said[0]["dates"])
        self.assertIn("week 4", said[0]["detail"].replace("weeks ", "week "))
        self.assertIn("4 km easy minimum", said[0]["detail"])


def unsaid_over(plan):
    """(week, runs) of each week with an easy or strides run longer than its long run that easy_longer_than_long
    does not name."""
    said = {d for x in said_of(plan, "easy_longer_than_long") for d in x["dates"]}
    out = []
    for w in plan["weeks"]:
        week = runs(w)
        longs = [s["km"] for s in week if s["role"] == "long"]
        over = [s for s in week if s["role"] in ("easy", "strides") and longs and s["km"] > max(longs)]
        if over and w["start"] not in said:
            out.append((w["week"], over))
    return out


class EveryRunGolden(unittest.TestCase):
    """No golden with runs plans an easy or strides run longer than its week's long run without saying so: the
    plans of runs, the triathlons (G13-G16) and the fitness plans (G17-G19)."""

    def test_easy_runs_over_the_long_run_are_said(self):
        for golden in (tpe.GOLDEN, tpm.GOLDEN, tpf.GOLDEN):
            for name in golden:
                with self.subTest(plan=name):
                    self.assertEqual(unsaid_over(answer(name, golden)), [])


class RunsOnAWeekLayout(unittest.TestCase):
    """The two rules for a run planned on a week layout that is no triathlon's (rules v7, 1.2.4): a fitness plan's
    and a run beside another sport's race. Before, G17's week 1 (a 7.2 km strides run, a 7.1 km long run) and
    week 4 (6.6 km and 6.4 km) said nothing, nor did any week whose free run days the easy minimum left without a
    run (G17: 4 run days, 2 runs in weeks 1, 2 and 4)."""

    @classmethod
    def setUpClass(cls):
        cls.g17 = answer("G17", tpf.GOLDEN)
        cls.weeks = {w["week"]: w for w in cls.g17["weeks"]}

    def test_g17_week_4_long_run_takes_the_excess(self):
        # a deload: the long run may grow to half of the week's 13.0 km, so it takes the strides run's 100 m over
        # it and the week keeps its km
        self.assertEqual(self.weeks[4]["planned_km"], 13.0)
        self.assertEqual(sorted((s["role"], s["km"]) for s in runs(self.weeks[4])), [("long", 6.5), ("strides", 6.5)])

    def test_g17_week_1_is_said(self):
        # a normal week: the long run is at its long target (half of the week's 14.3 km), so the strides run keeps
        # its 7.2 km and the warning names the week
        self.assertEqual(sorted((s["role"], s["km"]) for s in runs(self.weeks[1])), [("long", 7.1), ("strides", 7.2)])
        said = said_of(self.g17, "easy_longer_than_long")
        self.assertEqual(len(said), 1, said)
        self.assertEqual(said[0]["dates"], [self.weeks[1]["start"]])
        self.assertIn("week 1: 7.2 km, the long run 7.1 km", said[0]["detail"])

    def test_g17_names_its_merged_run_days_once(self):
        said = said_of(self.g17, "fewer_run_days")
        self.assertEqual(len(said), 1, said)
        self.assertIn("under the 4 km easy minimum", said[0]["detail"])
        for n in (1, 2, 4):
            self.assertIn(self.weeks[n]["start"], said[0]["dates"])
        self.assertIn("weeks 1-4", said[0]["detail"])

    def test_a_run_beside_a_bike_race(self):
        # a gran fondo with runs from about 14 km a week: the run's deload (week 4) has a 6.9 km strides run
        # beside a long run held at half of the week, and its free run days hold fewer runs
        inputs = pe.PlanInputs(
            race_date=D(2028, 4, 30),
            sport="bike",
            race_distance="custom",
            distance_m=110000.0,
            goal_time_s=4 * 3600,
            plan_sports=("bike", "run"),
        )
        plan = pe.plan_answer(pe.build_plan(inputs, pm.sample_snapshot(D(2027, 11, 24), [14] * 8, [4.0] * 8, [0] * 8)))
        self.assertEqual(unsaid_over(plan), [])
        week4 = next(w for w in plan["weeks"] if w["week"] == 4)
        self.assertEqual([x["dates"] for x in said_of(plan, "easy_longer_than_long")], [[week4["start"]]])
        said = said_of(plan, "fewer_run_days")
        self.assertEqual(len(said), 1, said)
        self.assertIn("under the 4 km easy minimum", said[0]["detail"])

    def test_a_triathlon_keeps_its_own_warning(self):
        # a triathlon's run has its own fewer_run_days (the fewer, longer runs under tri_easy_min_km) and
        # _cap_at_long_run: one warning, never a second one of the plans of runs
        for name in tpm.GOLDEN:
            with self.subTest(plan=name):
                plan = answer(name, tpm.GOLDEN)
                said = said_of(plan, "fewer_run_days")
                self.assertEqual(len(said), 1, said)
                self.assertIn("under 6 km each", said[0]["detail"])
                self.assertEqual(said_of(plan, "easy_longer_than_long"), [])


TRI_TAIL = "so the same km are on fewer run days; the long run, a quality run and a brick run stay as they are"


class TriathlonRunDaysTheEasyMinimumLeavesEmpty(unittest.TestCase):
    """A triathlon's one fewer_run_days also names the weeks whose easy runs only the 4 km easy minimum merges
    (rules v7, 1.2.4), as a plan of runs' does (Week.easy_runs_merged). It named only decision 4's fewer, longer
    runs (each would be under tri_easy_min_km, 6 km, in a normal or deload week), so a week whose free run days
    the easy minimum left without a run said nothing: G14's week 4 (a deload: two easy runs of 5.8 km on five
    free run days; 11.7 km is over one run's easy cap, so decision 4 keeps its two runs), G16's week 6 (one 7.9 km
    easy run beside the threshold and long runs), and the taper, race and B-race weeks. Still one warning, never
    two: its weeks are both rules' and its text gives each rule its weeks; a plan with only decision 4's weeks
    keeps the text it had."""

    @classmethod
    def setUpClass(cls):
        cls.built = {name: tpm.build(name) for name in tpm.GOLDEN}
        cls.plans = {name: pe.plan_answer(plan) for name, plan in cls.built.items()}

    def run_weeks(self, name):
        return [w for w in self.built[name]["_check"]["multi"].planners["run"].weeks if not w.history]

    def test_g14_week_4_is_named(self):
        plan = self.plans["G14"]
        week4 = next(w for w in plan["weeks"] if w["week"] == 4)
        self.assertEqual(
            sorted((s["role"], s["km"]) for s in runs(week4)), [("easy", 5.8), ("long", 11.7), ("strides", 5.8)]
        )
        # G14 runs Tuesday to Sunday: three of its six run days have no run
        start, ran = D.fromisoformat(week4["start"]), {s["date"] for s in runs(week4)}
        empty = [d for d in (start + dt.timedelta(days=i) for i in range(1, 7)) if d.isoformat() not in ran]
        self.assertEqual(len(empty), 3, empty)
        said = said_of(plan, "fewer_run_days")
        self.assertEqual(len(said), 1, said)
        self.assertIn(week4["start"], said[0]["dates"])

    def test_one_warning_names_both_rules_weeks(self):
        for name in tpm.GOLDEN:
            with self.subTest(plan=name):
                weeks = self.run_weeks(name)
                longer = [w for w in weeks if w.easy_runs_fewer]
                merged = [w for w in weeks if w.easy_runs_merged and not w.easy_runs_fewer]
                self.assertTrue(longer and merged)  # every triathlon golden has weeks of both
                said = said_of(self.plans[name], "fewer_run_days")
                self.assertEqual(len(said), 1, said)
                self.assertEqual(said[0]["dates"], sorted(w.start.isoformat() for w in longer + merged))
                self.assertIn(
                    f"under 6 km each ({pm.week_numbers_text([w.number for w in longer])}) or under the "
                    f"4 km easy minimum ({pm.week_numbers_text([w.number for w in merged])}), " + TRI_TAIL,
                    said[0]["detail"],
                )

    def test_g14s_text(self):
        self.assertEqual(
            said_of(self.plans["G14"], "fewer_run_days")[0]["detail"],
            (
                "27 week(s) plan fewer, longer easy runs than their free run days would hold (weeks 1-27): split over "
                "every free run day the easy runs would be under 6 km each (weeks 2-3, 5, 7, 9-11, 13-15, 17-19 and "
                "21-25) or under the 4 km easy minimum (weeks 1, 4, 6, 8, 12, 16, 20 and 26-27), " + TRI_TAIL
            ),
        )

    def test_only_decision_4s_weeks_keep_the_text(self):
        # the same G15 with no week the 4 km minimum alone merges: the text of rules v5
        mp = tpm.build("G15")["_check"]["multi"]
        for w in mp.planners["run"].weeks:
            if not w.easy_runs_fewer:
                w.easy_runs_merged = 0
        self.assertEqual(
            [x["detail"] for x in pm.fewer_run_days(mp)],
            [
                "16 week(s) plan fewer, longer easy runs than their free run days would hold (weeks 1-12, 16, 20, 24 "
                "and 28): split over every free run day the easy runs would be under 6 km each, " + TRI_TAIL
            ],
        )

    def test_only_the_easy_minimums_weeks(self):
        # decision 4's rule off (tri_easy_min_km at the easy minimum): the weeks the 4 km minimum merges, its text
        case = tpm.GOLDEN["G14"]
        off = dict(pe.RULES, tri_easy_min_km=pe.RULES["easy_min_km"])
        plan = pe.plan_answer(pe.build_plan(case["inputs"], case["snapshot"], off, what_if_runs=False))
        said = said_of(plan, "fewer_run_days")
        self.assertEqual(len(said), 1, said)
        week4 = next(w for w in plan["weeks"] if w["week"] == 4)
        self.assertIn(week4["start"], said[0]["dates"])
        self.assertRegex(
            said[0]["detail"],
            r"^\d+ week\(s\) plan fewer easy runs than their free run days would "
            r"hold \(weeks [^)]+\): split over every free run day the easy runs "
            r"would be under the 4 km easy minimum, " + TRI_TAIL + "$",
        )


if __name__ == "__main__":
    unittest.main()
