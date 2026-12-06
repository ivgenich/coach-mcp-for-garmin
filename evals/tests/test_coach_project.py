"""The coach Project text (recipes/coach-project/instructions.md) agrees with the server it describes. Offline:

    python -B -m unittest discover -s evals/tests -t . -p 'test_coach_project.py'

The text is a prompt, so what Claude does with it is measured by the live eval cases (the `coach` variant reads
this file). These tests only keep its names and fixed words true: every daily rule id the server has, and only
those, is in the rule-to-metric map; the coach note keeps the limits the owner chose (English, under 120 words,
"Drafted with Claude"); the "My details" lines stay. The server modules are read as text (ast), never imported.
"""

from __future__ import annotations

import ast
import os
import re
import unittest
from typing import Any

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PROJECT = os.path.join(REPO, "recipes", "coach-project", "instructions.md")
DAILY_STATUS = os.path.join(REPO, "ext", "daily_status.py")
WEEKLY_STATUS = os.path.join(REPO, "ext", "weekly_status.py")
COMPARE_PERIODS = os.path.join(REPO, "ext", "compare_periods.py")
# The "My details" placeholders the owner fills in; a release may add one, never drop one (their filled-in copy
# must still fit).
MY_DETAILS = (
    "SPORTS AND WATCH",
    "HR ZONES",
    "DATA TO IGNORE",
    "COACH",
    "GOAL",
    "RACES",
    "INJURIES / LIMITATIONS",
    "AVAILABILITY",
    "PREFERENCES",
)


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def section(text: str, heading: str) -> str:
    """The lines under `heading` up to the next heading of the same or a higher level ('' when it is absent)."""
    match = re.search(r"(?m)^%s[ \t]*$" % re.escape(heading), text)
    if match is None:
        return ""
    level = len(heading) - len(heading.lstrip("#"))
    rest = text[match.end() :]
    end = re.search(r"(?m)^#{1,%d} " % level, rest)
    return rest[: end.start()] if end else rest


def module_constant(path: str, name: str) -> Any:
    """A literal module-level constant of a Python file, read with ast."""
    for node in ast.parse(read(path)).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} not found in {os.path.relpath(path, REPO)}")


class TodaysLevel(unittest.TestCase):
    """## Today's level: the green-day rule (1.2.5) reads get_daily_status' in_range."""

    def setUp(self) -> None:
        self.text = read(PROJECT)
        self.part = section(self.text, "## Today's level")

    def test_section_reads_in_range_and_names_the_recommendation_field(self) -> None:
        self.assertTrue(self.part, "## Today's level is missing")
        for word in ("`in_range`", "`recommendation_en`", "`thresholds`", "within range", "never re-decide"):
            self.assertIn(word, self.part)
        # The server's own fields, so the rule names what the tool returns.
        self.assertIn('"in_range": in_range', read(DAILY_STATUS))
        self.assertIn('"recommendation_en": recommendation_en(', read(DAILY_STATUS))

    def test_rule_map_names_every_daily_rule_and_no_other(self) -> None:
        rules = set(module_constant(DAILY_STATUS, "FLAG_LEVELS"))
        self.assertTrue(rules)
        mapping = self.part.split("The rules:", 1)[1].splitlines()[0]
        self.assertEqual(set(re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", mapping)), rules)

    def test_pushback_is_restated_once_and_routed(self) -> None:
        flat = " ".join(self.part.split())
        self.assertIn("If I push back, restate the level and the recommendation once.", flat)
        self.assertIn("log_feedback", flat)
        self.assertIn("my coach", flat)

    def test_daily_status_line_points_to_the_section(self) -> None:
        line = next(x for x in self.text.splitlines() if x.startswith('- "How am I today?"'))
        self.assertIn("(Today's level, below)", line)
        self.assertLess(self.text.index('- "How am I today?"'), self.text.index("## Today's level"))


class NoteForMyCoach(unittest.TestCase):
    """## Note for my coach (1.2.5): a weekly note the athlete sends, drafted from the tools (owner decision D13)."""

    def setUp(self) -> None:
        self.text = read(PROJECT)
        self.part = " ".join(section(self.text, "## Note for my coach").split())

    def test_the_owner_limits(self) -> None:
        self.assertTrue(self.part, "## Note for my coach is missing")
        for words in ("English", "under 120 words", 'its last line is "Drafted with Claude"', "you send nothing"):
            self.assertIn(words, self.part)

    def test_numbers_only_from_the_weekly_tools(self) -> None:
        self.assertIn("(get_weekly_status)", self.part)
        self.assertIn("compare_periods over the same dates, if it is in your tool list", self.part)
        self.assertIn("Every number as a tool returned it, none of your own", self.part)
        self.assertIn("async def get_weekly_status(", read(WEEKLY_STATUS))
        self.assertIn("async def compare_periods(", read(COMPARE_PERIODS))

    def test_the_athletes_words_are_marked_and_the_coach_decides(self) -> None:
        self.assertIn("in my own words and marked as mine", self.part)
        self.assertIn("no diagnosis and no change to my sessions: my coach decides them", self.part)


class MyDetails(unittest.TestCase):
    def test_every_placeholder_line_stays(self) -> None:
        lines = section(read(PROJECT), "## My details (I fill these in)").strip().splitlines()
        self.assertEqual([x[1:].split(":", 1)[0] for x in lines], list(MY_DETAILS))
        self.assertTrue(all(x.startswith("[") and x.endswith("]") for x in lines))


if __name__ == "__main__":
    unittest.main()
