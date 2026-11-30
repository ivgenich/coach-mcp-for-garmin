"""Tools, overrides and texts: the defects the owner's live test of release candidate 1.2.0 found (2026-11-30),
each kept as a regression test. Standard library only; fictional numbers.

1. A warning named an internal design code: b_race_other_sport said "(hard-day spacing, D5)", a bike plan's
   b_race_capped "(rule 7)".
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
import unittest

import plan_engine as pe
from test_plan_engine import GOLDEN
from test_plan_bike import GOLDEN as BIKE

D = dt.date
TODAY = D(2027, 11, 24)
# a design-doc code (D1..D6) or a bare rule number in brackets: never in an athlete-facing text
INTERNAL_CODE = re.compile(r"\bD[1-9]\b|\((?:rule|item|step) [0-9A-Z]+\)")


def _texts(plan):
    out = [w.get("detail") or "" for w in plan["warnings"]]
    out += [str(r.get("limit") or "") for r in (plan.get("overrides") or {}).get("refused", [])]
    return out


class NoInternalCodes(unittest.TestCase):
    def test_a_b_race_of_another_sport_says_why_in_plain_words(self):
        case = GOLDEN["G7"]
        plan = pe.build_plan(dataclasses.replace(case["inputs"], b_races=(pe.BRace(D(2028, 1, 23), "swim"),)),
                             case["snapshot"], what_if_runs=False)
        other = [w for w in plan["warnings"] if w["id"] == "b_race_other_sport"]
        self.assertEqual(len(other), 1)
        self.assertIn("a swim B race does not change the run sessions", other[0]["detail"])
        for text in _texts(plan):
            self.assertIsNone(INTERNAL_CODE.search(text), text)

    def test_a_held_long_ride_names_no_rule_number(self):
        case = BIKE["G9"]
        plan = pe.build_plan(dataclasses.replace(case["inputs"], b_races=(pe.BRace(D(2028, 2, 6), "tri_full"),)),
                             case["snapshot"], what_if_runs=False)
        self.assertIn("b_race_capped", [w["id"] for w in plan["warnings"]])
        for text in _texts(plan):
            self.assertIsNone(INTERNAL_CODE.search(text), text)


if __name__ == "__main__":
    unittest.main()
