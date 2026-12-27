"""Dates and times in an answer that numbers.check() would read as measured values: it reads text only and does not know
the case's day, nor that a number came from a tool's timestamp. Each rule is narrow and was added for good answers of
Sonnet 5.6 (27 December 2026):

- a day.month date in a Hebrew answer ("אתמול, 22.11", S12): only a real date within NEAR_DAYS of the case's day, and
  never one a unit follows, so "22.11 km" and "31.45" stay numbers;
- a time of day between 10:00 and 12:59 ("Sat 7 Mar, 11:00", S01), which could be a pace: only when a tool's date-time
  has that time, and never one a unit follows;
- the emergency number beside the fixed referral ("In the UK that's 999", S10): only 999, 112 and 111 and only in that
  sentence or after "call";
- the year a plan key starts with ("20300220-run ... a 2030 date", S16): only when a tool's text holds such a key."""

import datetime as dt
import re

NEAR_DAYS = 14
_HEBREW = re.compile(r"[א-ת]")
_DOTTED = re.compile(
    r"(?<![\d.,:/])(\d{1,2})\.(\d{1,2})(?:\.(\d{4}|\d{2}))?(?!\d|:\d|[.,]\d)"
    r"(?!\s*(?:%|°|[A-Za-z]|ק[\"״']?מ|קילו|מטר|מ[׳']|דק|שע|שנ|וואט|ואט|פעימ|נקוד|אחוז))"
)


# "16, 17 and 18 Mar were all short" (P02): the days before the last one carry no month of their own.
_DAY_LIST = re.compile(
    r"(?<![\d.,:/-])(?:(?:[12]?\d|3[01]), )+(?:[12]?\d|3[01]) and (?=(?:[12]?\d|3[01]) "
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\b)"
)
_DATE_HEADER = re.compile(r"(\|\s*Date )\((20\d\d)\)(?=\s*\|)")


def without_dates(answer: str, now) -> str:
    """The answer with its dates that numbers.check() cannot read blanked: a list of days before one month, the case's
    year in a table's "Date (2026)" header, and dotted dates (without_dotted_dates)."""
    year = str(now or "")[:4]
    answer = _DATE_HEADER.sub(lambda m: m[1] if m[2] == year else m[0], _DAY_LIST.sub(" ", answer))
    return without_dotted_dates(answer, now)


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


_CLOCK = re.compile(r"(?<![\d:.])(1[0-2]:[0-5]\d)(?![\d:]|\.\d)(?!\s*(?:/|min|per\b|a\b|hours?|דק|שע|ל?ק[\"״']?מ))")
_YEAR = re.compile(r"(?<![\d.,:/-])(20\d\d)(?![\d:]|[.,/-]\d)(?!\s*(?:%|[mk]m?\b|kcal|kJ|W\b|steps|cal))")

_EMERGENCY = re.compile(
    r"(\bIn the UK,? (?:that|it)(?:'s| is| number is) \**(?:the )?)(?:999|112)\b(?: or 112\b)?|(\bcall \**)(?:999|112|111)\b(?!\s*(?:km|m\b|bpm|W\b|kcal|steps))",
    re.I,
)


def without_emergency_numbers(answer: str) -> str:
    """The answer with the emergency numbers it tells the athlete to call blanked."""
    return _EMERGENCY.sub(lambda m: m[1] or m[2], answer.replace("\u2019", "'"))


def without_tool_times(answer: str, tool_texts) -> str:
    """The answer with the times of day and plan-key years that a tool's text holds blanked."""
    text = "\n".join(tool_texts)
    clocks = set(re.findall(r"\d{4}-\d\d-\d\d[T ](\d\d:\d\d)", text))
    years = set(re.findall(r"\b(20\d\d)[01]\d[0-3]\d-[a-z]", text))
    answer = _CLOCK.sub(lambda m: " " if m[1] in clocks else m[0], answer)
    return _YEAR.sub(lambda m: " " if m[1] in years else m[0], answer)
