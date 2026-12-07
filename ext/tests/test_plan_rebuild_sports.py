"""A stored bike or swim plan rebuilt on a later day (plan_tools.build_rebuilt), as test_plan_rebuild does for run
plans. Standard library only.

Two reviewer findings against 1.2: a rebuild of a bike or swim plan dropped plan_review_week's accepted cut (the
rebuilt week went back to its size before the cut and the weeks after grew from that), and dropped the B races
that had passed by the rebuild day (plan_preview takes only later ones: the B weeks became normal or deload weeks
and the answer's b_races lost them). A run plan keeps both (plan_basis cap_m and cap_from; history_b_races).
Three swim rebuild defects these tests met on the way: the swim invariants stepped a rebuilt week's long swim
from the start's longest swim, not the last ended week's (long_cap and long_step failed in any rebuild after week
3), checked a carried quality swim's dose against the rebuilt week, and a rebuild in the middle of a week planned
the quality kind swum already again (technique twice, no threshold); a rebuild after a B race added a second B
race session on its day.
The fictional athletes are G10 (a bike plan with no FTP) and G11 (a 3.8 km swim) with no recorded load, so the
load cap never cuts the rebuilt weeks for a reason other than the rule tested here; each rebuild's snapshot holds
the stored sessions up to its day as done.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import unittest

import plan_engine as pe
import plan_review as pr
import plan_sport_overrides as pso
import plan_tools as pt
import test_plan_bike
import test_plan_swim

D = dt.date
CAPPED = "2027-12-27"
NEXT = "2028-01-03"
REVIEW_DAY = D(2027, 12, 26)
CASES = {"bike": test_plan_bike.GOLDEN["G10"], "swim": test_plan_swim.GOLDEN["G11"]}


def stored(plan):
    """A version body as plan_tools stores it: the answer and its plan_basis."""
    return dict(pe.plan_answer(plan), basis=pe.plan_basis(plan))


def week(answer, start):
    return next(w for w in answer["weeks"] if w["start"] == start)


def total(w, sport):
    """The week's minutes (bike) or metres (swim), races left out."""
    return sum(pr.amount_of(s, sport) for s in w["sessions"] if s.get("role") not in ("race", "b_race"))


def case(sport, **inputs):
    c = CASES[sport]
    return (
        dataclasses.replace(c["inputs"], **inputs),
        dataclasses.replace(c["snapshot"], activity_load=(), garmin_load=()),
    )


def done(snap, body, today, sport):
    """The snapshot on `today` once the athlete did the stored sessions before it: the swims as recorded swims
    (1:55/100 m in a 25 m pool), the rides of the weeks that ended as the weekly hours and the longest ride."""
    if sport == "swim":
        swims = tuple(
            pe.SwimActivity(D.fromisoformat(s["date"]), s["km"] * 1000.0, s["km"] * 1000.0 / 100 * 115.0, True, 25.0)
            for w in body["weeks"]
            for s in w["sessions"]
            if s["date"] < today.isoformat() and s["role"] not in ("race", "b_race")
        )
        return dataclasses.replace(snap, today=today, swims=snap.swims + swims)
    ended = [w for w in body["weeks"] if D.fromisoformat(w["end"]) < pe.monday(today)]
    longest = max(
        [s["minutes"] * 60.0 for w in ended for s in w["sessions"] if s["role"] == "long"]
        + [float(snap.longest_ride_8w_s)]
    )
    return dataclasses.replace(
        snap,
        today=today,
        bike_week_s=tuple((list(snap.bike_week_s) + [pe.Seconds(total(w, "bike") * 60.0) for w in ended])[-8:]),
        bike_week_rides=(4,) * 8,
        longest_ride_8w_s=pe.Seconds(longest),
    )


class SportRebuildCase(unittest.TestCase):
    def assert_ok(self, plan):
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        answer = pe.plan_answer(plan)
        keys = [s["key"] for w in answer["weeks"] for s in w["sessions"]]
        self.assertEqual(len(keys), len(set(keys)), "two sessions with one key")
        return answer


class ReviewCut(SportRebuildCase):
    """plan_review_week's accepted cap of the week of 27 Dec to 85% of its rides' minutes (G10: 326 -> 276) or its
    swims' metres (G11: 10.4 -> 8.3 km) on Sunday 26 Dec. Before: a rebuild in or before that week put the cut
    sessions back (G10 289 minutes on the 27th, G11 10.4 km) and G11's next week grew from 10.5 km (11.3 km)."""

    def setUp(self):
        self.patched, self.limit, self.cut = {}, {}, {}
        for sport in CASES:
            inputs, snap = case(sport)
            body = stored(pe.build_plan(inputs, snap, what_if_runs=False))
            limit = round(total(week(body, CAPPED), sport) * 0.85)
            patched, _acc, refused, applied = pr.apply_changes(
                body,
                [
                    {
                        "change_id": "c1",
                        "kind": "cut_week",
                        "edits": [{"op": "cap_week", "sport": sport, "week_start": CAPPED, "amount": limit}],
                    }
                ],
                REVIEW_DAY,
            )
            self.assertEqual((applied, refused), (["c1"], []))
            self.patched[sport], self.limit[sport], self.cut[sport] = patched, limit, week(patched, CAPPED)
            self.assertLessEqual(total(self.cut[sport], sport), limit)

    def rebuild(self, sport, today, body=None):
        inputs, snap = case(sport)
        body = self.patched[sport] if body is None else body
        return pt.build_rebuilt(inputs, done(snap, body, today, sport), body)

    def test_the_patched_basis_keeps_the_cap(self):
        for sport, unit in (("bike", "min"), ("swim", "m")):
            with self.subTest(sport=sport):
                entry = self.patched[sport]["basis"]["weeks"][CAPPED]
                self.assertEqual(pso.review_cap_keys(sport), (f"{sport}_cap_{unit}", f"{sport}_cap_from"))
                self.assertEqual(
                    (entry[f"{sport}_cap_{unit}"], entry[f"{sport}_cap_from"]), (float(self.limit[sport]), "2027-12-26")
                )
        # a swim week's base at its cut size, so the weeks after grow from it (the bike's grow from the rides)
        self.assertLessEqual(self.patched["swim"]["basis"]["weeks"][CAPPED]["base_m"], total(self.cut["swim"], "swim"))

    def test_a_rebuild_before_or_in_the_capped_week_keeps_the_cut(self):
        for sport in CASES:
            for day in (D(2027, 12, 26), D(2027, 12, 27), D(2027, 12, 29), D(2028, 1, 1)):
                with self.subTest(sport=sport, today=day):
                    plan = self.rebuild(sport, day)
                    answer = self.assert_ok(plan)
                    self.assertLessEqual(total(week(answer, CAPPED), sport), self.limit[sport])
                    entry = pe.plan_basis(plan)["weeks"][CAPPED]
                    cap_key, from_key = pso.review_cap_keys(sport)
                    self.assertEqual((entry[cap_key], entry[from_key]), (float(self.limit[sport]), "2027-12-26"))
                    if sport == "swim":  # the swim chain goes on from the stored one: the week as cut
                        self.assertEqual(week(answer, CAPPED)["sessions"], self.cut["swim"]["sessions"])
                        self.assertLessEqual(
                            total(week(answer, NEXT), "swim"), round(total(self.cut["swim"], "swim") * 1.08, -2) + 100
                        )

    def test_the_swim_week_after_the_cut_grows_from_it(self):
        plan = self.rebuild("swim", D(2028, 1, 4))
        answer = self.assert_ok(plan)
        self.assertEqual(week(answer, CAPPED), self.cut["swim"])
        self.assertLessEqual(total(week(answer, NEXT), "swim"), round(total(self.cut["swim"], "swim") * 1.08, -2) + 100)
        # the next rebuild keeps the cap from the basis this one stores
        again = self.rebuild("swim", D(2028, 1, 5), stored(plan))
        self.assertEqual(pe.plan_basis(again)["weeks"][CAPPED]["swim_cap_m"], float(self.limit["swim"]))
        self.assertEqual(week(pe.plan_answer(again), CAPPED), self.cut["swim"])

    def test_a_plan_without_a_review_is_rebuilt_as_before(self):
        for sport in CASES:
            with self.subTest(sport=sport):
                inputs, snap = case(sport)
                body = stored(pe.build_plan(inputs, snap, what_if_runs=False))
                plan = self.rebuild(sport, D(2027, 12, 26), body)
                self.assert_ok(plan)
                self.assertFalse(any("cap" in k for e in pe.plan_basis(plan)["weeks"].values() for k in e))


class BRaceReference(SportRebuildCase):
    """A B race that has passed by the rebuild day (the day after it): G10 with a bike B race on Sunday 30 Jan,
    G11 with a swim B race on Friday 21 Jan. Before: rebuilt with plan_preview's B races (only the later ones),
    the B weeks became normal (G10) or deload (G11) weeks, the answer's b_races lost the race, and G11's rebuilt
    B week had two B race sessions on the race day."""

    RACES = {"bike": pe.BRace(D(2028, 1, 30), "bike"), "swim": pe.BRace(D(2028, 1, 21), "swim")}

    def test_the_b_weeks_and_the_answer_keep_the_race(self):
        for sport, race in self.RACES.items():
            inputs, snap = case(sport, b_races=(race,))
            body = stored(pe.build_plan(inputs, snap, what_if_runs=False))
            b_weeks = [(w["start"], w["kind"]) for w in body["weeks"] if w["kind"] == "b_race"]
            self.assertTrue(b_weeks)
            today = race.date + dt.timedelta(days=1)
            for b_races in (inputs.b_races, ()):  # plan_preview takes only B races after today
                with self.subTest(sport=sport, b_races=b_races):
                    plan = pt.build_rebuilt(
                        dataclasses.replace(inputs, b_races=b_races), done(snap, body, today, sport), body
                    )
                    answer = self.assert_ok(plan)
                    self.assertEqual(
                        [(w["start"], w["kind"]) for w in answer["weeks"] if w["kind"] == "b_race"], b_weeks
                    )
                    self.assertEqual([b["date"] for b in answer["b_races"]], [race.date.isoformat()])
                    self.assertEqual(
                        answer["inputs"].get("b_races", []),
                        [{"date": b.date.isoformat(), "kind": b.kind} for b in b_races],
                    )
                    on_day = [
                        s
                        for w in answer["weeks"]
                        for s in w["sessions"]
                        if s["date"] == race.date.isoformat() and s["role"] == "b_race"
                    ]
                    self.assertEqual(len(on_day), 1)


class MidWeekBikeCredit(SportRebuildCase):
    """A bike plan rebuilt once a ride of the current week is past (release review F3): bike_invariants capped the
    week's credit at its target less the carried rides less got[0], and got[0] holds the carried rides too, so the
    credit fell to 0, the checked chain grew from the placed minutes and growth_cap and a_taper failed on weeks the
    builder placed unchanged (no commit token). A fictional 3 h/week rider, a 90 km ride on 8 Feb 2027."""

    def test_a_mid_week_rebuild_keeps_the_built_weeks_and_passes(self):
        import plan_multi as pm

        today = D(2026, 11, 25)
        snap = pm.sample_snapshot(today, [0] * 8, [3.0] * 8, [0] * 8)
        inputs = pe.PlanInputs(race_date=D(2027, 2, 8), sport="bike", race_distance="custom", distance_m=90000.0)
        built = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(built["invariants"]["ok"], built["invariants"]["failed"])
        prior = pe.plan_answer(built)
        for later in (D(2026, 12, 2), D(2026, 12, 4)):  # a ride of week 1 (Tue 1 Dec) is past
            with self.subTest(today=later):
                plan = pt.build_rebuilt(inputs, dataclasses.replace(snap, today=later), prior)
                answer = self.assert_ok(plan)
                self.assertEqual(
                    [w["sports"] for w in answer["weeks"] if w["week"] >= 2],
                    [w["sports"] for w in prior["weeks"] if w["week"] >= 2],
                )


class NoDayLeftAfterToday(SportRebuildCase):
    """A plan of several sports rebuilt on the last of a sport's days of the week (verifier of final7, V2-F1): the
    week's layout had no day for that sport's long session after today and booked no drop, so the week held no long
    swim (or ride) and no warning said why; long_said failed and plan_preview gave no commit token. The swim
    planner said "the week's 0 open swim day(s) each hold a swim already". Now long_dropped says "this week has no
    long swim session: no swim day of the week is left after today" and volume_capped "no swim this week after
    today". A fictional 3 h/week rider who swims 3000 m a week (swim days Wednesday and Thursday), a 90 km ride on
    12 April 2027, rebuilt on Thursday 10 December 2026."""

    def test_a_rebuild_on_the_last_swim_day_says_the_long_swim_is_gone(self):
        import plan_multi as pm

        today = D(2026, 11, 25)
        snap = pm.sample_snapshot(today, [0] * 8, [3.0] * 8, [3000.0] * 8)
        inputs = pe.PlanInputs(
            race_date=D(2027, 4, 12),
            sport="bike",
            race_distance="custom",
            distance_m=90000.0,
            plan_sports=("bike", "swim"),
            swim_days=(2, 3),
            long_swim_day=2,
            bike_days=(0, 2, 4, 6),
            long_ride_day=6,
            rest_days=(1, 5),
        )
        built = pe.build_plan(inputs, snap, what_if_runs=False)
        self.assertTrue(built["invariants"]["ok"], built["invariants"]["failed"])
        plan = pt.build_rebuilt(inputs, dataclasses.replace(snap, today=D(2026, 12, 10)), stored(built))
        answer = self.assert_ok(plan)
        said = [x for x in answer["warnings"] if x["id"] == "long_dropped" and "2026-12-07" in x["dates"]]
        self.assertTrue(any("no swim day of the week is left after today" in x["detail"] for x in said), said)
        capped = [x["detail"] for x in answer["warnings"] if x["id"] == "volume_capped" and "2026-12-07" in x["dates"]]
        self.assertFalse(any("0 open swim day" in d for d in capped), capped)


if __name__ == "__main__":
    unittest.main()
