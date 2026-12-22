"""The findability lint (evals/findability.py): every case's tool ranks in the top 5 of a keyword search over the
descriptions the server serves now, from the case's own prompt, or is a known miss that has not got worse. A
planted description that drops the words a prompt uses fails it. Offline, $0; the server runs in process.

    python -B -m unittest discover -s evals/tests -t . -p 'test_findability.py'
"""

from __future__ import annotations

import os
import tempfile
import unittest

from evals import findability as F
from evals import tool_search
from evals.cases import load_cases
from evals.tests.test_harness import HAVE_UPSTREAM, NEEDS_UPSTREAM

CASES_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cases")


class Pure(unittest.TestCase):
    TOOLS = [
        {"name": "get_daily_status", "description": "How you are today: train or rest."},
        {"name": "get_weekly_status", "description": "The week in review."},
        {"name": "get_sleep_summary", "description": "Last night's sleep."},
    ]

    def test_rank_is_search_without_a_cap(self):
        self.assertEqual(
            tool_search.rank("sleep today week", self.TOOLS)[:2], tool_search.search("sleep today week", self.TOOLS, 2)
        )
        self.assertEqual(len(tool_search.rank("today week sleep", self.TOOLS)), 3)

    def test_failures_and_known_misses(self):
        def r(case_id, rank):
            return F.Rank(case_id, "p", "t", rank, (), None)

        fail, notes = F.failures(
            [r("A", 1), r("B", 7), r("C", 9), r("D", None), r("E", 2)], {"C": 8, "D": None, "E": 6}
        )
        self.assertEqual(len(fail), 2)
        self.assertTrue(fail[0].startswith("B: t ranks 7"))
        self.assertIn("C: t ranks 9, worse than its known 8", fail[1])
        self.assertEqual(notes, ["E: now in the top 5; remove it from evals/findability.toml [known]"])

    def test_a_pinned_case_must_find_its_skill_first(self):
        def r(case_id, skill):
            return F.Rank(case_id, "p", "t", 1, (), skill)

        fail, _ = F.failures([r("A", "x"), r("A", "x"), r("B", "y"), r("C", None)], {}, {"A": "x", "B": "z", "C": "z"})
        self.assertEqual(
            fail,
            ["B: finds the skill y first, not z ('p')", "C: finds the skill none first, not z ('p')"],
        )
        self.assertEqual(F.failures([r("B", "y")], {})[0], [])

    def test_targets(self):
        cases = {c.id: c for c in load_cases(CASES_DIR)}
        self.assertEqual(F.targets(cases["T01"]), [(("get_daily_status",), False)])
        self.assertEqual(F.targets(cases["T06"]), [(("get_courses",), False), (("get_course_profile",), False)])
        self.assertEqual(F.targets(cases["T04"]), [(("get_sleep_summary", "get_daily_status"), True)])
        # ArtifactData is the runner's fake, not a server tool: R01 ranks only its server tool
        self.assertEqual(F.targets(cases["R01"]), [(("get_daily_status",), False)])

    def test_the_rules_file(self):
        known = F.load_rules()
        self.assertTrue(all(v is None or v > F.TOP for v in known.values()))
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write("[known]\nT01 = 3\n")
        self.addCleanup(os.unlink, f.name)
        with self.assertRaises(ValueError):
            F.load_rules(f.name)
        pinned = F.load_skill_rules()
        self.assertEqual(pinned["A01"], "workout-review")
        self.assertTrue({"S04", "S09", "S13", "S15"} <= set(pinned))
        self.assertNotIn("race-week", pinned.values())


@unittest.skipUnless(HAVE_UPSTREAM, NEEDS_UPSTREAM)
class OnTheServedTools(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = load_cases(CASES_DIR)
        cls.served = {}

        def serve(case):
            key = F._server_key(case)
            if key not in cls.served:
                cls.served[key] = F.served(case)
            return cls.served[key]

        cls.serve = staticmethod(serve)
        cls.ranks = F.rank_all(cls.cases, serve)

    def test_every_case_tool_is_findable_or_a_known_miss(self):
        fail, _ = F.failures(self.ranks, F.load_rules(), F.load_skill_rules())
        self.assertEqual(fail, [], "\n" + F.table([r for r in self.ranks if r.miss]))

    def test_most_case_tools_are_in_the_top_five(self):
        hits = sum(1 for r in self.ranks if not r.miss)
        self.assertGreaterEqual(len(self.ranks), 100)
        self.assertGreaterEqual(hits / len(self.ranks), 0.9)
        t01 = next(r for r in self.ranks if r.case_id == "T01")
        self.assertEqual((t01.tool, t01.rank), ("get_daily_status", 1))
        self.assertEqual(t01.skill, "morning-check-in")

    def test_a_planted_description_without_the_words_fails(self):
        def planted(case):
            tools, skills = self.serve(case)
            cut = [dict(t, description="Reports a level.") if t["name"] == "get_daily_status" else t for t in tools]
            return cut, skills

        ranks = F.rank_all([c for c in self.cases if c.id in ("T01", "T07")], planted)
        fail, _ = F.failures(ranks, F.load_rules())
        self.assertTrue(any(f.startswith("T01: get_daily_status ranks") for f in fail), fail)

    def test_race_week_comes_first_for_no_week_or_day_prompt(self):
        # 1.4.2: race-week took S04, S09, S13 and S15 before its description was narrowed.
        # F11 (1.4.5) names its race on the day itself: race-week comes first, and sends "am I ready?" to
        # get_daily_status.
        firsts = {r.case_id: r.skill for r in self.ranks}
        self.assertEqual([c for c, s in firsts.items() if s == "race-week"], ["F11"])


if __name__ == "__main__":
    unittest.main()
