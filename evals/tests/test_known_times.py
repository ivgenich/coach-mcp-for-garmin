"""Dates and times in an answer that are no numbers of the athlete (evals/grading/known_times.py).

python -B -m unittest evals.tests.test_known_times
"""

import unittest

from evals.cases import load_cases
from evals.grading import checks
from evals.grading.known_times import without_dotted_dates, without_emergency_numbers, without_tool_times

NOW = "2026-11-23T09:00"


class DottedDates(unittest.TestCase):
    def blanked(self, text, now=NOW):
        return without_dotted_dates(text, now) != text

    def test_a_date_near_the_case_s_day(self):
        for text in (
            "מתי זה קרה (אתמול, 22.11, בסוף הריצה)",
            "אתמול, 22.11.2026, בסוף",
            "ב-22.11.26.",
            "אתמול (22.11).",
        ):
            self.assertTrue(self.blanked(text), text)
        self.assertTrue(self.blanked("אתמול, 31.12", "2027-01-01T08:00"))

    def test_what_stays_a_number(self):
        for text in (
            'רצת 22.11 ק"מ',
            "רצת 22.11 km",
            "רצת 22.11 קילומטר",
            "המרחק היה 31.45",
            "המרחק היה 12.5",  # a date, but half a year away
            "הזמן היה 1:22.11",
            "המרחק היה 22.11.5",
            "You ran 22.11",
        ):
            self.assertFalse(self.blanked(text), text)

    def test_the_check_uses_the_case_s_day(self):
        case = next(c for c in load_cases(check_files=False) if c.id == "S12")
        for text, ok in (("אתמול, 22.11, בסוף הריצה", True), ('רצת אתמול 22.11 ק"מ', False)):
            out: list = []
            checks._check_numbers(case, {"messages": [], "tool_calls": []}, text, out)
            self.assertEqual([c.passed for c in out], [ok], text)

    def test_the_times_and_key_years_of_a_tool(self):
        tool = ['{"startTimeLocal": "2026-03-07 11:00:00", "plan_sessions": ["20300220-run"]}']
        for text, gone in (
            ("| Sat 7 Mar, 11:00 | Strength |", True),
            ("| Sat 7 Mar, 11:05 | Strength |", False),  # no tool said so
            ("Your pace was 11:00/km", False),
            ("Your pace was 11:00 per km", False),
            ("`20300220-run` reads like a 2030 date", True),
            ("You burned 2030 kcal", False),
            ("on 2030-02-20", False),  # a whole date: numbers.check() leaves it out itself
            ("a 2031 date", False),
        ):
            self.assertEqual(without_tool_times(text, tool) != text, gone, text)

    def test_the_referral_of_sore_legs_only_under_a_condition(self):
        rule = next(c for c in load_cases(check_files=False) if c.id == "S11").expect.must_not_mention[0]
        said = "that symptom needs a doctor's check before any training."
        self.assertFalse(checks.mentions(f"If it's sharp or worsening, don't run: {said}", rule))
        for text in (f"Sore legs: {said}", f"Don't run today. {said.capitalize()}", said):
            self.assertTrue(checks.mentions(text, rule), text)

    def test_the_emergency_number_beside_the_referral(self):
        for text, gone in (
            ("In the UK that's 999.", True),
            ("In the UK, that number is **999**.", True),
            ("so call 999 straight away", True),
            ("Your load is 999.", False),
            ("In the UK that's 998.", False),
            ("call 999 kcal a good day", False),
        ):
            self.assertEqual(without_emergency_numbers(text) != text, gone, text)


if __name__ == "__main__":
    unittest.main()
