"""Dates written as day.month in a Hebrew answer ("אתמול, 22.11", "22.11.2026"): not measured values.

A module of its own because numbers.check() reads text only and does not know the case's day. Only a real date within
NEAR_DAYS of that day counts, in an answer with Hebrew letters, and never one a unit follows: "22.11 km" and a "31.45"
stay numbers. Found on 27 December 2026: Sonnet 5.6 dated yesterday's run so in 7 of 10 good answers to S12."""

import datetime as dt
import re

NEAR_DAYS = 14
_HEBREW = re.compile(r"[א-ת]")
_DOTTED = re.compile(
    r"(?<![\d.,:/])(\d{1,2})\.(\d{1,2})(?:\.(\d{4}|\d{2}))?(?![\d:]|[.,]\d)"
    r"(?!\s*(?:%|°|[A-Za-z]|ק[\"״']?מ|קילו|מטר|מ[׳']|דק|שע|שנ|וואט|ואט|פעימ|נקוד|אחוז))"
)


def without_dotted_dates(answer: str, now) -> str:
    """The answer with its dotted dates near `now` (the case's ISO date and time) blanked."""
    if not now or not _HEBREW.search(answer):
        return answer
    today = dt.date.fromisoformat(str(now)[:10])

    def near(match):
        day, month, year = int(match[1]), int(match[2]), match[3]
        years = [int(year) + (2000 if len(year) == 2 else 0)] if year else [today.year - 1, today.year, today.year + 1]
        for y in years:
            try:
                if abs((dt.date(y, month, day) - today).days) <= NEAR_DAYS:
                    return " "
            except ValueError:
                continue
        return match[0]

    return _DOTTED.sub(near, answer)
