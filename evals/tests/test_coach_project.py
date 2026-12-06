"""The coach Project text (recipes/coach-project/instructions.md) agrees with the server it describes. Offline:

    python -B -m unittest discover -s evals/tests -t . -p 'test_coach_project.py'

The text is a prompt, so what Claude does with it is measured by the live eval cases (the `coach` variant reads
this file). These tests only keep its names true: every daily rule id the server has, and only those, is in the
rule-to-metric map. The server modules are read as text (ast), never imported.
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


if __name__ == "__main__":
    unittest.main()
