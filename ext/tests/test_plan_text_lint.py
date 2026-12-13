"""Text lint of the plan answers (1.2.0 app test, round 5): the warning, assumption, structure and invariant texts of
every golden plan and of a set of fictional plans that reach the templates the goldens miss (every role of every
sport, a yard pool, a B race, small weeks) read right. No article before a placeholder is hard-coded in the plan
modules' source ("a intervals ride", "a easy swim" came from f"a {role}"); no rendered text says "a" before a vowel
or "an" before a consonant; a yard pool's step never pairs yards with a per-100-m pace, nor metres with a
per-100-yd one. Standard library only.
"""

from __future__ import annotations

import datetime as dt
import glob
import json
import os
import re
import unittest

import plan_engine as pe
import plan_multi as pm

HERE = os.path.dirname(os.path.abspath(__file__))
EXT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # ext/: the modules under test
D = dt.date
TODAY = D(2027, 11, 24)
RUN_KM = [25, 28, 26, 30, 27, 29, 28, 30]
BIKE_H = [3, 3.5, 3, 4, 3.5, 4, 3.5, 4]
SWIM_M = [3000, 3500, 3000, 3500, 3200, 3600, 3400, 3600]

# the modules whose strings become plan answers, warnings and refusals
TEXT_MODULES = (
    "plan_engine/__init__.py",
    "plan_engine/rules.py",
    "plan_engine/sessions.py",
    "plan_engine/planners.py",
    "plan_engine/inputs.py",
    "plan_engine/weeks.py",
    "plan_engine/paces.py",
    "plan_engine/calendar.py",
    "plan_engine/model.py",
    "plan_engine/cap.py",
    "plan_engine/history.py",
    "plan_engine/targets.py",
    "plan_engine/fill_parts.py",
    "plan_engine/place.py",
    "plan_engine/fill.py",
    "plan_engine/checks.py",
    "plan_engine/overrides.py",
    "plan_engine/answer.py",
    "plan_engine/build_core.py",
    "plan_engine/pacing.py",
    "plan_engine/after.py",
    "plan_engine/samples.py",
    "plan_engine/whatif.py",
    "plan_multi/__init__.py",
    "plan_multi/rules.py",
    "plan_multi/layout.py",
    "plan_multi/planners.py",
    "plan_multi/cap.py",
    "plan_multi/facts.py",
    "plan_multi/weeks.py",
    "plan_multi/checks.py",
    "plan_multi/invariants.py",
    "plan_multi/answers.py",
    "plan_multi/overrides.py",
    "plan_multi/build.py",
    "plan_multi/whatif.py",
    "plan_ride/__init__.py",
    "plan_ride/state.py",
    "plan_ride/targets.py",
    "plan_ride/fill_easy.py",
    "plan_ride/fill.py",
    "plan_ride/cap.py",
    "plan_ride/checks.py",
    "plan_ride/weeks.py",
    "plan_ride/answers.py",
    "plan_swim/__init__.py",
    "plan_swim/rules.py",
    "plan_swim/pool.py",
    "plan_swim/sessions.py",
    "plan_swim/place.py",
    "plan_swim/week_notes.py",
    "plan_swim/fill.py",
    "plan_swim/cap.py",
    "plan_swim/checks.py",
    "plan_swim/weeks.py",
    "plan_swim/answers.py",
    "plan_bike.py",
    "plan_tri.py",
    "plan_sport_overrides.py",
    "plan_tools/__init__.py",
    "plan_tools/texts.py",
    "plan_tools/parse.py",
    "plan_tools/inputs.py",
    "plan_tools/snapshot.py",
    "plan_tools/answers.py",
    "plan_tools/build_queue.py",
    "plan_tools/feedback.py",
    "plan_tools/service.py",
    "plan_review/__init__.py",
    "plan_review/rules.py",
    "plan_review/sessions.py",
    "plan_review/run_rules.py",
    "plan_review/sport_rules.py",
    "plan_review/run_edits.py",
    "plan_review/sport_edits.py",
    "plan_review/apply.py",
    "plan_review_tools.py",
    "plan_tracking/__init__.py",
    "plan_tracking/config.py",
    "plan_tracking/links.py",
    "plan_tracking/state.py",
    "plan_sports.py",
    "plan_fitness.py",
)
HARD_ARTICLE = re.compile(r"\b[aA]n? \{")
A_BEFORE_VOWEL = re.compile(r"\ba [aeiouAEIOU]\w")
AN_BEFORE_CONSONANT = re.compile(r"\ban (?!mp\b|MP\b|[aeiouAEIOU8])\w")
YD_WITH_M_PACE = re.compile(r"\d yd [^,()]*?/100 m\b")
M_WITH_YD_PACE = re.compile(r"\d m [^,()]*?/100 yd\b")


def texts(plan):
    """Every human-readable text of a plan answer: warnings, assumptions, failed and held invariants, session
    structures and notes."""
    out = [str(x.get("detail", "")) for x in plan.get("warnings") or []]
    out += [str(x.get("detail", "")) for x in plan.get("assumptions") or []]
    inv = plan.get("invariants") or {}
    out += [str(x.get("detail", "")) for key in ("failed", "held", "not_enforced") for x in inv.get(key) or []]
    for w in plan.get("weeks") or []:
        for s in w.get("sessions") or []:
            out += [str(s.get("structure") or ""), str(s.get("note") or "")]
    return [t for t in out if t]


def lint(text):
    problems = []
    for name, rx in (
        ("a before a vowel", A_BEFORE_VOWEL),
        ("an before a consonant", AN_BEFORE_CONSONANT),
        ("yards at a per-100-m pace", YD_WITH_M_PACE),
        ("metres at a per-100-yd pace", M_WITH_YD_PACE),
    ):
        m = rx.search(text)
        if m:
            problems.append(f"{name}: ...{text[max(0, m.start() - 40) : m.end() + 40]}...")
    return problems


def fictional_plans():
    """Plans that reach the templates of every role and unit: a sprint and a 70.3 (small weeks: quality_too_small
    for an intervals ride), swim plans in a 25 yd and a 25 m pool (a downgraded swim, the race step), a 10K with a
    bike B race and a run plan with a half-distance triathlon B race (B_KIND_TEXT), a gran fondo."""
    snap = pm.sample_snapshot(TODAY, RUN_KM, BIKE_H, SWIM_M)
    small = pm.sample_snapshot(TODAY, [12] * 8, [1.5] * 8, [1500] * 8)
    cases = [
        (pe.PlanInputs(race_date=D(2028, 3, 12), sport="tri", race_distance="sprint", tri_preset="sprint"), snap),
        (
            pe.PlanInputs(
                race_date=D(2028, 3, 12),
                sport="tri",
                race_distance="sprint",
                tri_preset="sprint",
                bike_quality=2,
                quality_given=("bike",),
            ),
            small,
        ),
        (
            pe.PlanInputs(
                race_date=D(2028, 6, 4),
                sport="tri",
                race_distance="70.3",
                tri_preset="70.3",
                b_races=(pe.BRace(D(2028, 4, 23), "tri_olympic"),),
            ),
            snap,
        ),
        (
            pe.PlanInputs(
                race_date=D(2028, 4, 16),
                sport="swim",
                race_distance="custom",
                distance_m=3800.0,
                pool_length_m=22.86,
                goal_time_s=3600,
            ),
            snap,
        ),
        (
            pe.PlanInputs(
                race_date=D(2028, 4, 16),
                sport="swim",
                race_distance="custom",
                distance_m=1500.0,
                pool_length_m=25.0,
                swim_days=(1, 3),
                swim_quality=2,
            ),
            small,
        ),
        (
            pe.PlanInputs(race_date=D(2028, 3, 5), race_distance="10k", b_races=(pe.BRace(D(2028, 2, 13), "bike"),)),
            snap,
        ),
        (
            pe.PlanInputs(
                race_date=D(2028, 4, 30),
                race_distance="half",
                b_races=(pe.BRace(D(2028, 3, 26), "tri_half"), pe.BRace(D(2028, 2, 20), "tri_olympic")),
            ),
            snap,
        ),
        (
            pe.PlanInputs(
                race_date=D(2028, 5, 7),
                sport="bike",
                race_distance="custom",
                distance_m=120000.0,
                bike_days=(1, 3, 5),
                long_ride_day=5,
            ),
            snap,
        ),
    ]
    return [pe.plan_answer(pe.build_plan(i, s, what_if_runs=False)) for i, s in cases]


class ArticlesInSource(unittest.TestCase):
    def test_no_hard_coded_article_before_a_placeholder(self):
        found = []
        for name in TEXT_MODULES:
            with open(os.path.join(EXT, name), encoding="utf-8") as fh:
                for n, line in enumerate(fh, 1):
                    if HARD_ARTICLE.search(line):
                        found.append(f"{name}:{n}: {line.strip()}")
        self.assertEqual(found, [], "use plan_engine.a_an() for an article before a placeholder")


class ArticleHelper(unittest.TestCase):
    def test_every_role_kind_and_sport_gets_its_article(self):
        words = set(pe.ROLES) | set(pe.B_KIND_TEXT.values()) | set(pe.B_RACE_KINDS) | {"run", "bike", "swim", "tri"}
        words |= {"drill", "technique", "sweetspot", "half", "marathon", "5k", "10k", "custom", "70.3", "full"}
        for w in sorted(words):
            with self.subTest(word=w):
                self.assertEqual(lint(pe.a_an(w) + " ride"), [])
        self.assertEqual(pe.a_an("intervals"), "an intervals")
        self.assertEqual(pe.a_an("easy"), "an easy")
        self.assertEqual(pe.a_an("olympic triathlon"), "an olympic triathlon")
        self.assertEqual(pe.a_an("mp"), "an mp")
        self.assertEqual(pe.a_an("long"), "a long")
        self.assertEqual(pe.a_an("threshold"), "a threshold")


class RenderedTexts(unittest.TestCase):
    def test_golden_plans_read_right(self):
        paths = sorted(glob.glob(os.path.join(HERE, "fixtures", "plan", "g*.json")))
        self.assertGreaterEqual(len(paths), 16)
        for path in paths:
            with open(path, encoding="ascii") as fh:
                plan = json.load(fh)["plan"]
            for t in texts(plan):
                with self.subTest(golden=os.path.basename(path), text=t[:80]):
                    self.assertEqual(lint(t), [])

    def test_fictional_plans_of_every_role_and_unit_read_right(self):
        for plan in fictional_plans():
            for t in texts(plan):
                with self.subTest(race=plan["race"], text=t[:80]):
                    self.assertEqual(lint(t), [])

    def test_the_lint_catches_what_it_is_for(self):
        self.assertTrue(lint("the week is too small for a intervals ride"))
        self.assertTrue(lint("a easy swim instead"))
        self.assertTrue(lint("an long run"))
        self.assertTrue(lint("4374 yd race at 1:40-1:43/100 m"))
        self.assertTrue(lint("4000 m race at 1:40-1:43/100 yd"))
        self.assertEqual(lint("an mp session, an 8 km run, a 1500 m swim, 4374 yd race at 1:40-1:43/100 yd"), [])


if __name__ == "__main__":
    unittest.main()
