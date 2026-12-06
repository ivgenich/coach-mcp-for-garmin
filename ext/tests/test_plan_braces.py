"""Plan rules v4, step E: B races of every sport and the overrides of bike and swim plans.

    cd ext && python3 -m unittest discover -s tests -t tests -p test_plan_braces.py -v

B races: tri_sprint, tri_olympic, bike and swim join tri_full, tri_half and run; each kind's recovery days, mini-taper
days, long-session limits and estimated minutes; D5 decides which sports a B race shapes (a run or bike B race the
runs and rides, a swim B race the swims, a triathlon all). Overrides: a bike plan's and a swim plan's move and reduce
edits in their own unit (minutes, m), refused when they would add load or break a rule. The Hypothesis property at
the end (bounded, derandomized) checks that no accepted edit raises a week's load or its long session in any sport.
Fictional sample athletes only (the step B and C goldens' snapshots).
"""

import dataclasses
import datetime as dt
import unittest

import plan_engine as pe
import plan_multi
import plan_review
import plan_sport_overrides as pso
import plan_tools as pt
from test_plan_bike import GOLDEN as BIKE
from test_plan_swim import GOLDEN as SWIM

from test_hyp_support import given, HAVE_HYPOTHESIS, HealthCheck, settings, st

D = dt.date
O = pe.Override
NEW_KINDS = ("tri_sprint", "tri_olympic", "bike", "swim")
RUN_INPUTS = pe.PlanInputs(race_date=D(2027, 4, 18), goal_time_s=4 * 3600)


def run_snap():
    from test_plan_engine import _shape_snap

    return _shape_snap()


def build(inputs, snap):
    return pe.build_plan(inputs, snap, what_if_runs=False)


def g9(**kw):
    return build(dataclasses.replace(BIKE["G9"]["inputs"], **kw), BIKE["G9"]["snapshot"])


def g11(**kw):
    return build(dataclasses.replace(SWIM["G11"]["inputs"], **kw), SWIM["G11"]["snapshot"])


def sessions(plan):
    return [s for w in plan["weeks"] for s in w["sessions"]]


def warning_ids(plan):
    return {w["id"] for w in plan["warnings"]}


class BRaceRules(unittest.TestCase):
    def test_kinds_and_numbers(self):
        self.assertEqual(pe.B_RACE_KINDS, ("tri_full", "tri_half", "run") + NEW_KINDS)
        r = pe.RULES
        self.assertEqual(
            {k: r["b_recovery_days"][k] for k in NEW_KINDS}, {"tri_sprint": 3, "tri_olympic": 4, "bike": 4, "swim": 2}
        )
        self.assertEqual(
            r["b_race_v4"],
            {
                "mini_taper_days": {"tri_sprint": 3, "tri_olympic": 4, "bike": 3, "swim": 2},
                "minutes": {"tri_sprint": 90, "tri_olympic": 165, "bike": 180, "swim": 60},
            },
        )
        self.assertEqual(
            {k: r["b_race"]["long_after_of_peak"][k] for k in NEW_KINDS},
            {"tri_sprint": 0.80, "tri_olympic": 0.75, "bike": 0.75, "swim": 0.85},
        )
        # the acwr rules echo of every stored plan stays as it was
        self.assertEqual(r["acwr"]["b_race_minutes"], {"tri_full": 750, "tri_half": 330, "run": 120})

    def test_d5_blocks(self):
        expect = {"run": {"run", "bike"}, "bike": {"run", "bike"}, "swim": {"swim"}}
        for kind in pe.B_RACE_KINDS:
            got = {sport for sport in ("run", "bike", "swim") if pe.b_race_blocks(kind, sport)}
            self.assertEqual(got, expect.get(kind, {"run", "bike", "swim"}), kind)

    def test_minutes_of_the_new_kinds(self):
        model = pe.LoadModel({"all": 1.0}, None, {}, {}, [], True, None)
        for kind, mins in (("tri_sprint", 90), ("tri_olympic", 165), ("bike", 180), ("swim", 60)):
            self.assertEqual(pe.b_race_minutes(pe.BRace(D(2028, 1, 1), kind), model), mins)

    def test_windows_for(self):
        race = pe.BRace(D(2028, 1, 9), "swim")
        tri = pe.BRace(D(2028, 2, 9), "tri_sprint")
        ws = [pe.BWindow(race, (), ()), pe.BWindow(tri, (), ())]
        self.assertEqual([w.race.kind for w in pe.windows_for(ws, "run")], ["tri_sprint"])
        self.assertEqual([w.race.kind for w in pe.windows_for(ws, "swim")], ["swim", "tri_sprint"])

    def test_inputs(self):
        for kind in pe.B_RACE_KINDS:
            pe.check_inputs(dataclasses.replace(BIKE["G9"]["inputs"], b_races=(pe.BRace(D(2028, 2, 6), kind),)))
            pe.check_inputs(dataclasses.replace(SWIM["G11"]["inputs"], b_races=(pe.BRace(D(2028, 2, 6), kind),)))
            pe.check_inputs(dataclasses.replace(RUN_INPUTS, b_races=(pe.BRace(D(2027, 2, 6), kind),)))
        for base in (BIKE["G9"]["inputs"], SWIM["G11"]["inputs"], RUN_INPUTS):
            with self.assertRaisesRegex(pe.PlanError, "tri_olympic, tri_sprint, run, bike or swim"):
                pe.check_inputs(dataclasses.replace(base, b_races=(pe.BRace(D(2028, 2, 6), "ironman"),)))
        got = pt.parse_b_races("2028-01-09:tri_sprint, 2028-02-06:swim, 2028-03-05:bike, 2028-03-26:tri_olympic")
        self.assertEqual([b.kind for b in got], ["tri_sprint", "swim", "bike", "tri_olympic"])


class BRacesPerSport(unittest.TestCase):
    def window_days(self, plan, kind):
        b = plan["b_races"][0]
        self.assertEqual(b["kind"], kind)
        first, last = D.fromisoformat(b["mini_taper"][0]), D.fromisoformat(b["recovery"][1])
        return {first + dt.timedelta(days=i) for i in range((last - first).days + 1)}, D.fromisoformat(b["date"])

    def check_window(self, plan, kind, sport):
        days, day = self.window_days(plan, kind)
        mini = pe.RULES["b_race_v4"]["mini_taper_days"].get(kind, pe.RULES["b_mini_taper_days"])
        self.assertEqual(len(days), mini + 1 + pe.RULES["b_recovery_days"][kind])
        for s in sessions(plan):
            d = D.fromisoformat(s["date"])
            if s.get("sport", "run") != sport or s["role"] in ("race", "b_race") or d not in days:
                continue
            self.assertNotEqual(d, day, s)
            self.assertFalse(s["hard_or_long"], s)
        self.assertEqual([s["date"] for s in sessions(plan) if s["role"] == "b_race"], [day.isoformat()])
        self.assertEqual([b["kind"] for b in plan["acwr"]["b_races"]], [kind])

    def test_bike_plan(self):
        base = g9()
        for kind in pe.B_RACE_KINDS:
            with self.subTest(kind=kind):
                plan = g9(b_races=(pe.BRace(D(2028, 2, 6), kind),))
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                if kind == "swim":  # D5: a swim B race does not shape the rides
                    self.assertEqual(plan["b_races"], [])
                    self.assertIn("b_race_other_sport", warning_ids(plan))
                    self.assertEqual(plan["weeks"], base["weeks"])
                    continue
                self.check_window(plan, kind, "bike")
                self.assertIn("b_windows", plan["invariants"]["checked"])
                week = next(w for w in plan["weeks"] if w["start"] == "2028-01-31")
                self.assertEqual(week["kind"], "b_race")
                self.assertLess(
                    week["sports"]["bike"]["planned_min"],
                    next(w for w in base["weeks"] if w["start"] == "2028-01-31")["sports"]["bike"]["planned_min"],
                )
        self.assertNotIn("b_windows", base["invariants"]["checked"])  # the B-race-free plans' list stays

    def test_bike_long_ride_around_a_b_race(self):
        plan = g9(b_races=(pe.BRace(D(2028, 2, 6), "bike"),))
        longs = {s["date"]: s["minutes"] for s in sessions(plan) if s["role"] == "long"}
        # (G9's peak long ride before the window: 320 min since its long ride builds toward the event, 1.2.0 app test)
        self.assertLessEqual(longs["2028-01-29"], 0.70 * 320)  # 8 days before: 0.70 x the peak long ride
        self.assertIn("2028-01-29", [d for w in plan["warnings"] if w["id"] == "b_race_capped" for d in w["dates"]])
        self.assertLessEqual(longs["2028-02-12"], 0.75 * 320)  # the first one after a bike B race: 0.75 x
        full = g9(b_races=(pe.BRace(D(2028, 2, 6), "tri_full"),))
        after = [
            d for d in (s["date"] for s in sessions(full) if s["role"] == "long") if "2028-02-06" < d < "2028-02-16"
        ]
        self.assertEqual(after, [])  # a full-distance triathlon: no long ride within 10 days

    def test_the_bike_hold_names_its_b_race(self):
        # 1.2.0 app test: the ride's b_race_capped said only "around a B race"; it names the race and how, as the
        # run's does (plan_engine.b_long_reason)
        full = g9(b_races=(pe.BRace(D(2028, 2, 6), "tri_full"),))
        texts = {d: w["detail"] for w in full["warnings"] if w["id"] == "b_race_capped" for d in w["dates"]}
        self.assertEqual(
            texts["2028-01-29"],
            "the long ride is held at 220 min, 8 days before the full-distance "
            "triathlon B race on 2028-02-06; the minutes taken off are not made "
            "up",
        )
        self.assertIn("the first long ride after the full-distance triathlon B race on 2028-02-06", texts["2028-02-19"])
        self.assertEqual(
            texts["2028-02-03"], "easy rides around the full-distance triathlon B race on 2028-02-06 are at most 60 min"
        )
        self.assertFalse([t for t in texts.values() if "around a B race" in t])

    def test_swim_plan(self):
        base = g11()
        for kind in pe.B_RACE_KINDS:
            with self.subTest(kind=kind):
                plan = g11(b_races=(pe.BRace(D(2028, 1, 21), kind),))
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                if kind in ("run", "bike"):  # D5: a run or bike B race does not shape the swims
                    self.assertEqual(plan["b_races"], [])
                    self.assertIn("b_race_other_sport", warning_ids(plan))
                    self.assertEqual(plan["weeks"], base["weeks"])
                    continue
                self.check_window(plan, kind, "swim")

    def test_run_plan(self):
        from test_plan_engine import _shape_inputs

        base = build(_shape_inputs(), run_snap())
        for kind in pe.B_RACE_KINDS:
            with self.subTest(kind=kind):
                plan = build(_shape_inputs(pe.BRace(D(2028, 1, 28), kind)), run_snap())
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                if kind == "swim":
                    self.assertEqual(plan["b_races"], [])
                    self.assertEqual(plan["weeks"], base["weeks"])
                    continue
                self.check_window(plan, kind, "run")

    def test_b_windows_invariant_catches_a_hard_ride(self):
        plan = g9(b_races=(pe.BRace(D(2028, 2, 6), "bike"),))
        bp = plan["_check"]["bike"]
        weeks = plan["_check"]["weeks"]
        w = next(x for x in weeks if x.start == D(2028, 1, 31))
        easy = next(s for s in w.sessions if s.date == D(2028, 2, 4) or s.date == D(2028, 2, 5))
        w.sessions[w.sessions.index(easy)] = plan_multi.pb.make_ride(
            easy.key, easy.date, "threshold", work=(2, 600, 300)
        )
        failed = {i["id"]: i["detail"] for i in plan_multi.check_plan(plan) if not i["ok"]}
        self.assertIn("b_windows", failed)
        self.assertIn("threshold ride in a B window", failed["b_windows"])
        del bp


class BikeOverrides(unittest.TestCase):
    def applied(self, *edits):
        plan = g9(overrides=tuple(edits))
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        return plan

    def week(self, plan, start):
        return next(w for w in plan["weeks"] if w["start"] == start)

    def test_each_kind(self):
        base = g9()
        cases = [
            (
                O("cap_week_km", week_start=D(2028, 1, 24), minutes=460),
                "2028-01-24",
                lambda w: w["sports"]["bike"]["planned_min"] <= 460,
            ),
            (
                O("cap_long", date=D(2028, 2, 5), minutes=180, sport="bike"),
                "2028-01-31",
                lambda w: w["sports"]["bike"]["long_min"] == 180,
            ),
            (
                O("cap_km", date=D(2028, 2, 2), minutes=45),
                "2028-01-31",
                lambda w: any(s["date"] == "2028-02-02" and s["minutes"] == 45 for s in w["sessions"]),
            ),
            (
                O("easy", date=D(2028, 2, 1)),
                "2028-01-31",
                lambda w: any(s["date"] == "2028-02-01" and s["role"] == "easy" for s in w["sessions"]),
            ),
            (
                O("rest", date=D(2028, 2, 2)),
                "2028-01-31",
                lambda w: not any(s["date"] == "2028-02-02" for s in w["sessions"]),
            ),
            # (1.2.0 app test: G9's long ride builds toward its event, so that week holds one easy ride, not two)
            (O("move", key="20280202-bike", date=D(2028, 2, 1)), "2028-01-31", None),
            (
                O("swap", date=D(2028, 1, 19), date_b=D(2028, 1, 20)),
                "2028-01-17",
                lambda w: (
                    [s["minutes"] for s in w["sessions"] if s["date"] in ("2028-01-19", "2028-01-20")] == [50, 50]
                ),
            ),
            (
                O("long_run_day", week_start=D(2028, 1, 17), weekday=6),
                "2028-01-17",
                lambda w: any(s["date"] == "2028-01-23" and s["role"] == "long" for s in w["sessions"]),
            ),
        ]
        for edit, start, check in cases:
            with self.subTest(edit=edit.kind):
                plan = g9(overrides=(edit,))
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                if edit.kind == "move":  # an easy ride already on that day
                    self.assertEqual(plan["overrides"]["refused"][0]["rule"], "one_session_per_sport_per_day")
                    continue
                self.assertEqual(plan["overrides"]["applied"], [edit.echo()], plan["overrides"]["refused"])
                week = self.week(plan, start)
                if check is not None:
                    self.assertTrue(check(week), week)
                self.assertLessEqual(
                    week["sports"]["bike"]["planned_min"], self.week(base, start)["sports"]["bike"]["planned_min"]
                )
                self.assertEqual(plan["_check"]["ctx"].applied_overrides, [edit])

    def test_refusals(self):
        cases = [
            (O("cap_week_km", week_start=D(2028, 1, 24), minutes=900), "raises_load"),
            (O("cap_long", date=D(2028, 2, 5), km=10.0), "unit"),
            (O("cap_long", date=D(2028, 2, 5), m=1000.0), "unit"),
            (O("cap_long", date=D(2028, 2, 5)), "minutes_required"),
            (O("cap_long", date=D(2028, 2, 5), minutes=20), "min_size"),
            (O("cap_long", date=D(2028, 2, 2), minutes=50), "not_long"),
            (O("cap_km", date=D(2028, 2, 1), minutes=50), "cap_km_role"),
            (O("cap_km", date=D(2028, 2, 2), minutes=500), "raises_load"),
            (O("rest", date=D(2028, 2, 2), sport="swim"), "not_for_sport"),
            (O("rest", date=D(2028, 2, 4)), "no_session_that_day"),
            (O("easy", date=D(2028, 2, 2)), "already_easy"),
            (O("easy", key="20280204-bike"), "unknown_session"),
            (O("move", key="20280205-bike", date=D(2028, 2, 4)), "not_a_ride_day"),
            (O("move", key="20280205-bike", date=D(2028, 2, 8)), "move_within_week"),
            (O("move", key="20280205-bike"), "date_required"),
            (O("swap", date=D(2028, 2, 2)), "two_dates_required"),
            (O("swap", date=D(2028, 2, 4), date_b=D(2028, 1, 31)), "nothing_to_swap"),
            (O("cap_week_km", week_start=D(2028, 2, 1), minutes=100), "unknown_week"),
            (O("long_run_day", week_start=D(2028, 1, 31)), "weekday_required"),
            (O("rest", date=D(2028, 4, 15)), "race_day"),
            (O("move", key="20280203-bike", date=D(2028, 2, 2)), "one_session_per_sport_per_day"),
            (O("rest", key="x", date=D(2028, 2, 2), km=3.0), "unit"),
        ]
        for edit, rule in cases:
            with self.subTest(edit=edit, rule=rule):
                plan = g9(overrides=(edit,))
                self.assertEqual([r["rule"] for r in plan["overrides"]["refused"]], [rule])
                self.assertEqual(plan["overrides"]["applied"], [])
                self.assertTrue(plan["invariants"]["ok"])

    def test_a_rule_break_is_undone(self):
        # the threshold ride moved next to the long ride: two hard days in a row
        plan = g9(
            overrides=(
                O("swap", date=D(2028, 2, 2), date_b=D(2028, 2, 3)),
                O("move", key="20280203-bike", date=D(2028, 2, 4)),
            )
        )
        refused = [r["rule"] for r in plan["overrides"]["refused"]]
        self.assertTrue(refused)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])

    def test_reduce_counts_as_built(self):
        # a shortened long ride is not the next week's step reference: the plan's rules still hold
        plan = g9(overrides=(O("cap_long", date=D(2028, 1, 29), minutes=120),))
        self.assertEqual(len(plan["overrides"]["applied"]), 1)
        self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
        self.assertIn("override_relaxed", warning_ids(plan))
        self.assertEqual(
            self.week(plan, "2028-01-31")["sports"]["bike"]["long_min"],
            self.week(g9(), "2028-01-31")["sports"]["bike"]["long_min"],
        )


class SwimOverrides(unittest.TestCase):
    def test_each_kind(self):
        base = g11()
        week = next(w for w in base["weeks"] if w["start"] == "2028-01-31")
        by_role = {s["role"]: s for s in week["sessions"]}
        long_day = D.fromisoformat(by_role["long"]["date"])
        easy_day = D.fromisoformat(by_role["easy"]["date"])
        hard_day = D.fromisoformat(next(s["date"] for s in week["sessions"] if s["role"] in ("threshold", "intervals")))
        cases = [
            O("cap_week_km", week_start=D(2028, 1, 31), m=10000),
            O("cap_long", date=long_day, m=3000, sport="swim"),
            O("cap_km", date=easy_day, m=2000),
            O("easy", date=hard_day),
            O("rest", date=easy_day),
            O("long_run_day", week_start=D(2028, 1, 31), weekday=easy_day.weekday()),
        ]
        for edit in cases:
            with self.subTest(edit=edit.kind):
                plan = g11(overrides=(edit,))
                self.assertTrue(plan["invariants"]["ok"], plan["invariants"]["failed"])
                self.assertEqual(plan["overrides"]["applied"], [edit.echo()], plan["overrides"]["refused"])
                got = next(w for w in plan["weeks"] if w["start"] == "2028-01-31")["sports"]["swim"]
                self.assertLessEqual(got["planned"], week["sports"]["swim"]["planned"])
                self.assertLessEqual(got["long"] or 0, week["sports"]["swim"]["long"])
        plan = g11(overrides=(O("cap_long", date=long_day, m=3000),))
        self.assertEqual(next(w for w in plan["weeks"] if w["start"] == "2028-01-31")["sports"]["swim"]["long"], 3000)

    def test_refusals(self):
        base = g11()
        week = next(w for w in base["weeks"] if w["start"] == "2028-01-31")
        long_day = D.fromisoformat(next(s["date"] for s in week["sessions"] if s["role"] == "long"))
        cases = [
            (O("cap_week_km", week_start=D(2028, 1, 31), m=99999), "raises_load"),
            (O("cap_week_km", week_start=D(2028, 1, 31), km=5.0), "unit"),
            (O("cap_long", date=long_day, minutes=60), "unit"),
            (O("cap_long", date=long_day, m=500), "min_size"),
            (O("cap_long", date=long_day, m=9000), "raises_load"),
            (O("rest", date=long_day, sport="bike"), "not_for_sport"),
        ]
        for edit, rule in cases:
            with self.subTest(rule=rule):
                plan = g11(overrides=(edit,))
                self.assertEqual([r["rule"] for r in plan["overrides"]["refused"]], [rule])
                self.assertTrue(plan["invariants"]["ok"])


class RunAndTools(unittest.TestCase):
    def test_run_plan_refuses_other_sports_edits(self):
        from test_plan_engine import _shape_inputs

        inputs = _shape_inputs()
        plan = build(
            dataclasses.replace(
                inputs,
                overrides=(
                    O("rest", date=D(2028, 1, 25), sport="bike"),
                    O("cap_week_km", week_start=D(2028, 1, 24), minutes=200),
                ),
            ),
            run_snap(),
        )
        self.assertEqual([r["rule"] for r in plan["overrides"]["refused"]], ["not_for_sport", "not_for_sport"])
        same = build(dataclasses.replace(inputs, overrides=(O("rest", date=D(2028, 1, 25), sport="run"),)), run_snap())
        plain = build(dataclasses.replace(inputs, overrides=(O("rest", date=D(2028, 1, 25)),)), run_snap())
        self.assertEqual(same["weeks"], plain["weeks"])

    def test_parse_overrides(self):
        got = pt.parse_overrides(
            '[{"kind": "cap_long", "date": "2028-02-05", "minutes": 180, "sport": "bike"},'
            ' {"kind": "cap_week_km", "week_start": "2028-01-31", "m": 9000}]'
        )
        self.assertEqual(got[0], O("cap_long", date=D(2028, 2, 5), minutes=180.0, sport="bike"))
        self.assertEqual(got[1], O("cap_week_km", week_start=D(2028, 1, 31), m=9000.0))
        self.assertEqual(got[0].echo(), {"kind": "cap_long", "date": "2028-02-05", "sport": "bike", "minutes": 180.0})
        for bad in (
            '[{"kind": "rest", "date": "2028-02-05", "sport": "rowing"}]',
            '[{"kind": "cap_long", "date": "2028-02-05", "minutes": -1}]',
            '[{"kind": "cap_long", "date": "2028-02-05", "m": true}]',
            '[{"kind": "cap_long", "date": "2028-02-05"}]',
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(pt.BadInput):
                    pt.parse_overrides(bad)

    def test_echo_round_trip(self):
        inputs = dataclasses.replace(
            BIKE["G9"]["inputs"],
            overrides=(O("cap_long", date=D(2028, 2, 5), minutes=180.0, sport="bike"), O("rest", date=D(2028, 2, 2))),
        )
        back = plan_review.inputs_from_echo(inputs.echo())
        self.assertEqual(back.overrides, inputs.overrides)

    def test_as_built_without_edits_is_the_plan(self):
        plan = g9()
        ctx = plan["_check"]["ctx"]
        self.assertEqual(pso.as_built(plan["_check"]["weeks"], ctx), plan["_check"]["weeks"])


# --- property: no accepted edit raises a week's load or its long session -------------------------------------------


def _loads(plan, sport):
    """{week start: (planned, long)} in the sport's unit."""
    out = {}
    for w in plan["weeks"]:
        v = w["sports"][sport]
        out[w["start"]] = (v["planned_min"], v["long_min"] or 0) if sport == "bike" else (v["planned"], v["long"] or 0)
    return out


BASES = {}


def _base(sport):
    if sport not in BASES:
        BASES[sport] = g9() if sport == "bike" else g11()
    return BASES[sport]


@st.composite
def edits_case(draw):
    sport = draw(st.sampled_from(("bike", "swim")))
    plan = _base(sport)
    weeks = [w for w in plan["weeks"] if w["sessions"] and w["kind"] != "week0"]
    unit = "minutes" if sport == "bike" else "m"
    out = []
    for _ in range(draw(st.integers(1, 3))):
        w = draw(st.sampled_from(weeks))
        start = D.fromisoformat(w["start"])
        mine = [s for s in w["sessions"] if s["role"] not in ("race", "b_race")]
        if not mine:
            continue
        s = draw(st.sampled_from(mine))
        day = D.fromisoformat(s["date"])
        size = s["minutes"] if sport == "bike" else s["m"]
        planned = w["sports"][sport]["planned_min" if sport == "bike" else "planned"]
        kind = draw(st.sampled_from(pe.OVERRIDE_KINDS))
        frac = draw(st.sampled_from((0.3, 0.6, 0.9, 1.0, 1.2)))
        other = start + dt.timedelta(days=draw(st.integers(0, 6)))
        if kind == "move":
            out.append(O("move", key=s["key"], date=other))
        elif kind == "swap":
            out.append(O("swap", date=day, date_b=other))
        elif kind in ("rest", "easy"):
            out.append(O(kind, date=day))
        elif kind == "cap_week_km":
            out.append(O(kind, week_start=start, **{unit: round(planned * frac)}))
        elif kind == "long_run_day":
            out.append(O(kind, week_start=start, weekday=other.weekday()))
        else:  # cap_km, cap_long
            out.append(O(kind, date=day, **{unit: round((size or 0) * frac)}))
    return sport, tuple(out)


@unittest.skipUnless(HAVE_HYPOTHESIS, "needs hypothesis")
class OverrideProperties(unittest.TestCase):
    @settings(
        max_examples=25,
        deadline=None,
        derandomize=True,
        database=None,
        suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
    )
    @given(edits_case())
    def test_edits_never_add_load(self, case):
        sport, edits = case
        base = _base(sport)
        plan = g9(overrides=edits) if sport == "bike" else g11(overrides=edits)
        self.assertTrue(plan["invariants"]["ok"], (edits, plan["invariants"]["failed"]))
        self.assertEqual(len(plan["overrides"]["applied"]) + len(plan["overrides"]["refused"]), len(edits))
        before, after = _loads(base, sport), _loads(plan, sport)
        for start, (planned, long_) in after.items():
            self.assertLessEqual(planned, before[start][0], (start, edits))
            self.assertLessEqual(long_, before[start][1], (start, edits))


if __name__ == "__main__":
    unittest.main()
