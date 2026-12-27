"""Dates written as day.month in a Hebrew answer are no numbers of the athlete (evals/grading/dotted_dates.py).

python -B -m unittest evals.tests.test_dotted_dates
"""

import unittest

from evals.cases import load_cases
from evals.grading import checks
from evals.grading.dotted_dates import without_dotted_dates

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


if __name__ == "__main__":
    unittest.main()
