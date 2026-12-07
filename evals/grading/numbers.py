"""The no-invented-numbers check: every number in the answer must come from a tool result of the same trial,
or be correct arithmetic on such numbers ("computed"), which a case may forbid too (server_computes).

answer_numbers() reads the numbers in an answer: decimals, "1,234", signed values ("-5", "+3"), percents,
ranges ("5-8 %" is 5 and 8, "between -5 and -8" is -5 and -8), durations ("6:15", "1:02:30", "6 h 15 min"),
paces ("5:30 /km") and a unit after a number (km, m, mi, h, min, s, ms, kg, lb, %, bpm, km/h, k). It skips
what is not a measured value: dates ("2026-03-18", "18 March", "March 1-7", "Wed 18"), times of day ("06:30",
"7 am", "at 6:30"), time-zone offsets, list markers ("1. "), a scale after a number ("52/100", "8 out of
10"), and digits inside words or ordinals ("VO2max", "Z2", "3rd", "0badc0de"). "6h45" is one duration.
Numbers written as words ("three") are not read. A number with no unit followed by "days", "nights" or
"weeks" is marked as a span of days (Num.span), for the date spans below.

tool_numbers() reads every number in the tool result texts (JSON or not, strings included), and every "h:mm"
there also as hours and minutes; the thresholds, thresholds_athlete and sources subtrees, time-stamp fields and
dates are left out (pool_text()). The pace of one activity from its own distance and duration (also per 100 m),
a named race's length and the pace of its goal time are unit conversions and count as tool numbers too. A window
length in a key name ("avg_28d", "5min_high") grounds "28-day" and "5 min".

computed_numbers() and percent_numbers() give the arithmetic an answer may do on the JSON tool values, each with
the derivation the report prints. Only these, so that an invented number rarely matches one by chance:
- differences of two same-unit values in one list or one object ("the long run grew by 1.8 km"), list totals,
  differences of two distances of one result, and start/end spans ("6 h 41 min in bed");
- the average of one key over the items of one list (one value per key and list);
- the sum of the first or the last N items of one list under one unit key ("the last 5 runs" are the first 5 of
  a newest-first list), never another subset;
- a percent change, a share (one value as a percent of the other) or a ratio of two values of the same dimension
  in one result, and only when the answer itself states both values (each matched as a tool number); a percent
  must carry "%", a ratio "x"; a change stated as a rise ("+12%", "12% more", "up 12%", "rose by 12%", "an
  increase of 12%") must be the rise, one stated as a fall ("-12%", "12% lower", "down 12%") the fall, never the
  reverse change;
- the days between two anchor dates of one result (a start, end or date field outside a list, and the first and
  the last item of a list), only for a number followed by days, nights or weeks, and only when the result has
  at most SPAN_DATES_MAX anchor dates.
Never arithmetic on computed numbers ("a percent of a percent"), and never a percent change of percent-valued
fields, whose keys carry no unit word. A key's unit word is its last word ("distance_km"); a rate
("pace_sec_per_km") has none, and "<x>_min" is a minimum, not minutes, when <x> is not a time ("spo2_min",
"hr_min") or its object also has "<x>_max" or "<x>_avg". A computed value is matched with the same rounding rule as a tool value:
the answer may round it to the precision it shows, no further, and only in a unit of its own dimension, converted
exactly (a sum of metres as m, km or mi; a sum of heart rates is never a pace, a sum of seconds never "8 s" by way
of milliseconds); with no unit, only in its key's own unit, and never as a count of days. The average of a key
with no unit word (a load, a score) matches only a number with no unit, or with "%" for a percent field. A
start/end span keeps the unit conversions of a tool number: its keys name no unit. Not derived: differences of
paces ("8 s/km slower"), sums across results, and any other subset of a list.

An answer number with no unit takes the unit of its markdown table column header ("| km |", "Pace (min/km)")
or a "km"/"mi" written before it ("km 7.7 to 14") or after the range it starts ("from 13.4 to 15.2 km"). General guidance about sleep, drink and fuel amounts ("aim for
7-8 hours", "the 7-9 hours most adults need", "7-9 hours usually recommended", "go to bed 30-45 minutes
earlier", "drink 500 ml") is not data about the athlete and is skipped.

check() matches each answer number against the tool numbers, allowing:
- rounding to the precision the answer shows (6.25 -> "6.3" or "6"; 87.5 -> "88 %"; 6.5 == 6.50);
- unit conversions selected by the answer's unit (m <-> km <-> mi, s <-> min <-> h, ms, cm -> km, kg <-> lb,
  m/s -> km/h and pace, a fraction -> percent);
- durations: "6:15" == 6.25 h == 375 min == 22,500 s; "5:30 /km" == 330 s/km or 3.03 m/s; a pace may also be
  cut to whole seconds (298.6 s/km as "4:58 /km");
- a positive answer number against a negative tool number ("5 below" for -5), never the reverse.
A unit word may follow a hyphen ("a 67-minute ride"); a hyphen after a letter is not a sign (Hebrew "ב-6");
Hebrew dates ("18–24 במאי 2026") and a season with its year ("autumn 2025", "בסתיו 2025") are skipped like
English dates.
Numbers in the user's prompt, and in the tool descriptions and schemas the model was given ("max_long_km 10
to 32"), are exempt. Whole numbers 0-10 with no unit that no tool returned are reported as "soft" (counts, list
positions, "Zone 2") and do not fail the check (SOFT_MAX), even where some arithmetic would give them.

The order: exempt, matched (a tool number), soft, computed, invented. check() passes when nothing is invented;
with server_computes (the case's question is one the server computes, as compare_periods does), a computed
number fails as well.

Standard library only. Pure functions, no I/O.
"""

import bisect
import datetime as dt
import json
import math
import re
from dataclasses import dataclass, field
from typing import NamedTuple

SOFT_MAX = 10  # unmatched whole numbers 0..SOFT_MAX without a unit are soft (reported, not failing)
# Limits of the computed numbers (see the module text). A result over a limit gives none of that kind.
PERCENT_OPERANDS_MAX = 12  # values of one dimension in one result, stated in the answer, that pair into percents
SPAN_DATES_MAX = 8  # anchor dates in one result that give date spans

_M = (
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?"
    r"|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
)
_W = r"mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:rs(?:day)?)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?"
# Hebrew month names, with the one-letter prefixes written onto them ("במאי": in May, "מאפריל": from April).
_HM = (
    r"(?:[בלמוה]|עד\s)?(?:ינואר|פברואר|מרץ|מרס|אפריל|מאי|יוני|יולי|אוגוסט|ספטמבר|אוקטובר|נובמבר|"
    r"דצמבר)"
)
_ORD = r"(?:st|nd|rd|th)?"
_TO = r"\s*(?:-|–|—|to|and|through|until|till)\s*"
_I = re.IGNORECASE

# Spans removed before numbers are read (dates, times of day, offsets, list markers), in this order.
# An emergency or health-line phone number in a red-flag referral (live run 20261206T183849Z, S10 and S12: "call
# emergency services (999 in the UK)", "NHS 111", "(בישראל 101, בבריטניה 999 או 112)"): a number to call, not data.
# Only these numbers (UK 999, 111; EU 112; US 911, 988; Australia 000; Israel 101, Magen David Adom), only with
# a call word on the same line shortly before or after ("999/112" is two of them), and never with a unit after it
# (_measured_after): "I'd call it hard: HR 112 bpm" is a measurement, not a phone number.
_CALL_NUMBER_RE = re.compile(r"(?<![\d.,:])(?:999|111|112|911|988|000|101)(?![\d]|[.,:]\d)")
_CALL_WORD_RE = re.compile(
    r"\b(?:emergency|emergencies|ambulance|nhs|call|calling|dial|ring|phone|helpline|urgent)\b"
    r"|חירום|מד[\"״]א|אמבולנס|חייג|התקשר",
    _I,
)


_BEATS_RE = re.compile(r"\s*-?\s*(?:heart\s*)?beats?\b|\s*heartbeats?\b", _I)  # "112 beats per minute"
_PAREN_RE = re.compile(r"\s*\(\s*")


def _measured_after(text, pos) -> bool:
    """True when a unit follows the number ending at `pos`: "112 bpm", "999 m", "111%", "112 (bpm)", "112 beats
    per minute", "111 heartbeats a minute"."""
    if _unit_at(text, pos)[0] is not None or _BEATS_RE.match(text, pos):
        return True
    paren = _PAREN_RE.match(text, pos)
    if not paren:
        return False
    unit, end = _unit_at(text, paren.end())
    return unit is not None and re.match(r"\s*\)", text[end:]) is not None


def _strip_call_numbers(text):
    for m in _CALL_NUMBER_RE.finditer(text):
        if _measured_after(text, m.end()):
            continue  # a measured value, not a number to call
        line_start = text.rfind("\n", 0, m.start()) + 1
        line_end = text.find("\n", m.end())
        line_end = len(text) if line_end < 0 else line_end
        if _CALL_WORD_RE.search(text[max(line_start, m.start() - 80) : min(line_end, m.end() + 40)]):
            text = _blank(text, m.start(), m.end())
    return text


_EXEMPT = [
    re.compile(p, _I | re.M)
    for p in (
        r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?\b",
        r"(?<![\d.])\d{1,2}/\d{1,2}/\d{2,4}(?!\d)(?!\.\d)",
        rf"\b\d{{1,2}}{_ORD}{_TO}\d{{1,2}}{_ORD}\s+(?:of\s+)?(?:{_M})\b\.?(?:,?\s+\d{{4}})?",
        rf"\b(?:{_M})\.?\s+\d{{1,2}}{_ORD}{_TO}\d{{1,2}}{_ORD}\b(?:,?\s+\d{{4}})?",
        rf"\b(?:{_M})\.?\s+\d{{1,2}}{_ORD}\b(?:,?\s+\d{{4}})?",
        rf"\b\d{{1,2}}{_ORD}\s+(?:of\s+)?(?:{_M})\b\.?(?:,?\s+\d{{4}})?",
        rf"\b(?:{_M})\.?\s+\d{{4}}\b",
        # Hebrew dates (live run 20261125T200810Z, H07): "18–24 במאי 2026", "27 באוקטובר 2025", "מאפריל 2025".
        rf"(?<![\d.])\d{{1,2}}(?:{_TO}\d{{1,2}})?\s*{_HM}(?![א-ת])(?:,?\s+\d{{4}})?",
        rf"{_HM}(?![א-ת])\s+\d{{4}}\b",
        # A season and year: "autumn 2025", "בסתיו 2025" (in autumn 2025).
        r"(?:\b(?:spring|summer|autumn|fall|winter)|(?<![א-ת])[בלמוה]?(?:אביב|קיץ|סתיו|חורף))\s+(?:of\s+)?"
        r"(?:19|20)\d\d\b",
        rf"\b(?:{_W})\b\.?,?\s+(?:the\s+)?(?:[1-9]|[12]\d|3[01]){_ORD}\b(?![.,]\d)(?!\s?[%/a-z])",
        r"\b(?:utc|gmt)\s*[+-]\s*\d{1,2}(?::?\d{2})?\b",
        r"(?<![\d:])\d{1,2}(?::[0-5]\d)?\s*(?:a\.?m\.?|p\.?m\.?)(?![a-z])",
        r"(?<![\d:])(?:0\d|1[3-9]|2[0-3]):[0-5]\d(?::[0-5]\d)?(?![\d:])",
        r"\b(?:at|by|until|till)\s+(?:about\s+|around\s+)?\d{1,2}:[0-5]\d(?![\d:])",
        r"(?<=\d)\s?/\s?(?:10|100)\b(?![.,]\d)(?!\s?m(?![a-z]))",
        r"\bout of (?:10|100)\b(?![.,]\d)",
        r"^\s*(?:[-*]\s+)?\d{1,3}[.)]\s",
        # General guidance that is not data about the athlete: sleep, drink and fuel amounts after "aim for" /
        # "get closer to" / "drink", and a range "most adults need" (live run T04: "the 7–9 hours most adults
        # need"). Only these units: a target pace, HR or load stays a number that must be grounded.
        r"\b(?:aim(?:s|ing)? for|get closer to|try to get|drink(?:ing)?)\s+(?:about\s+|around\s+|roughly\s+)?"
        r"\d+(?:\.\d+)?(?:\s*(?:-|–|to)\s*\d+(?:\.\d+)?)?\s*(?:h|hrs?|hours?|ml|l|litres?|liters?|g|grams?)(?![a-z])",
        r"\b\d+(?:\.\d+)?(?:\s*(?:-|–|to)\s*\d+(?:\.\d+)?)?\s*(?:h|hrs?|hours?|ml|l|litres?|liters?|g|grams?)"
        r"(?:\s+(?:range|window))?\s+(?:that\s+)?(?:most|many|healthy)\s+(?:adults|people|athletes|runners)\b",
        # "Most adults need 7–9 hours", "the 7–9 hours usually recommended", "going to bed 30–45 minutes earlier"
        # (live Opus run 20261124T090917Z, T04): generic sleep advice, not a value of the athlete's night.
        r"\b(?:most|many|healthy)\s+(?:adults|people|athletes|runners)\s+(?:need|aim for|should get|do best on)\s+"
        r"(?:about\s+|around\s+)?\d+(?:\.\d+)?(?:\s*(?:-|–|to)\s*\d+(?:\.\d+)?)?\s*(?:h|hrs?|hours?)(?![a-z])",
        r"\b\d+(?:\.\d+)?(?:\s*(?:-|–|to)\s*\d+(?:\.\d+)?)?\s*(?:h|hrs?|hours?)\s+(?:usually\s+|generally\s+|commonly\s+)?"
        r"recommended\b",
        r"\b(?:go(?:ing)?|get(?:ting)?)\s+to\s+bed\s+(?:about\s+|around\s+)?\d+(?:\s*(?:-|–|to)\s*\d+)?\s*"
        r"(?:min|mins|minutes)\s+earlier\b",
        # The length of the answer itself: "under 120 words", "It is 117 words" (N01's coach note).
        r"\b\d{2,4}\s+words\b",
    )
]

_UNITS = (
    ("kmh", r"km/h|kph|km per hour"),
    ("pace_100m", r"/\s?100\s?m|per 100\s?m"),
    ("pace_km", r"/\s?km|min/km|per km|per kilomet(?:er|re)"),
    ("pace_mi", r"/\s?mi|min/mi|per mile"),
    ("%", r"%|percent|per cent"),
    ("km", r"km|kms|kilomet(?:er|re)s?"),
    ("mi", r"mi|miles?"),
    ("ms", r"ms|milliseconds?"),
    ("min", r"min|mins|minutes?"),
    ("h", r"h|hr|hrs|hours?"),
    ("s", r"s|sec|secs|seconds?"),
    ("m", r"m|meters?|metres?"),
    ("kg", r"kg|kilos?|kilograms?"),
    ("lb", r"lbs?|pounds?"),
    ("bpm", r"bpm"),
    ("k", r"k"),
    ("x", r"x|×"),
)
_UNIT_RE = re.compile(r"\s?(?:" + "|".join(f"(?P<u{i}>{rx})" for i, (_, rx) in enumerate(_UNITS)) + r")(?![a-z])", _I)

_HMIN_RE = re.compile(r"(?<![\w.])(\d{1,3})\s?h\s?([0-5]\d)(?![\d.:])", _I)  # "6h45": 6 h 45 min
_COMPOUND_RE = re.compile(
    r"(?<![\w.])(\d{1,3})\s*(?:h|hr|hrs|hours?)\s*(?:and\s+)?(\d{1,2})\s*"
    r"(?:m|min|mins|minutes?)(?![a-z])",
    _I,
)
_CLOCK_RE = re.compile(r"(?<![\w.:])(\d{1,3}):([0-5]\d)(?::([0-5]\d))?(?![\d:])")
_PLAIN_RE = re.compile(r"(?<![a-wyzA-WYZ_\d.,])([+-]?)(\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.(\d+))?")
_TOOL_NUM_RE = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?|(?<![\w.])\d{1,3}(?:,\d{3})+(?![\d.])")
# A window length in a key name ("avg_28d", "hrv_7d", "last_28_days", "last_night_5min_high_hrv_ms"): the answer
# may name the window ("28-day average", "over 28 days", "highest 5 min"; live Opus run 20261124T090917Z,
# F07/K02/P01/T05).
_WINDOW_KEY_RE = re.compile(r"\"[a-z_]*?_(\d{1,3})_?(?:d|days?|w|wk|weeks?|min)(?:_[a-z_]*)?\"\s*:", _I)
_TOOL_CLOCK_RE = re.compile(r"(?<!\d)(\d{1,3}):([0-5]\d)(?::([0-5]\d))?(?!\d)")

_CONV = {
    None: (1,),
    "x": (1,),
    "bpm": (1,),
    "%": (1, 100),
    "km": (1, 1 / 1000, 1 / 100000, 1.609344),
    "k": (1, 1 / 1000),
    "m": (1, 1000, 1 / 100, 1 / 60, 60),
    "mi": (1, 1 / 1609.344, 1 / 1.609344, 1 / 160934.4),
    "h": (1, 1 / 60, 1 / 3600, 1 / 3600000),
    "min": (1, 60, 1 / 60, 1 / 60000),
    "s": (1, 60, 3600, 1 / 1000),
    "ms": (1, 1000),
    "kg": (1, 1 / 1000, 1 / 2.20462262),
    "lb": (1, 2.20462262, 1 / 453.59237),
    "kmh": (1, 3.6),
}


@dataclass(frozen=True)
class Num:
    """One number read from an answer. kind is "plain", "clock" (a:b or a:b:c) or "pace" (a:b per km/mi)."""

    text: str
    value: float
    decimals: int = 0
    unit: str | None = None
    kind: str = "plain"
    parts: tuple = ()
    span: str | None = None  # "day" or "week": a number with no unit followed by days, nights or weeks
    direction: int = 0  # +1 a stated rise ("+12%", "12% more"), -1 a stated fall ("-12%", "12% lower"), 0 neither

    def __str__(self):
        return self.text


@dataclass
class NumberReport:
    """What check() found: numbers matched (a tool number), exempt (in the prompt), unmatched (invented: no tool
    number and no computed one), soft (small whole numbers) and computed ((Num, derivation) pairs)."""

    matched: list
    exempt: list
    unmatched: list
    soft: list
    computed: list = field(default_factory=list)
    server_computes: bool = False  # computed numbers fail too
    label: str = "invented"  # the word for unmatched numbers in detail()

    @property
    def passed(self) -> bool:
        return not self.unmatched and not (self.server_computes and self.computed)

    def detail(self) -> str:
        parts = [f"{len(self.matched)} matched"]
        if self.exempt:
            parts.append(f"{len(self.exempt)} from the prompt")
        if self.unmatched:
            parts.append(f"{self.label}: " + ", ".join(repr(n.text) for n in self.unmatched))
        if self.computed:
            head = "computed, failing: the server computes these here" if self.server_computes else "computed"
            parts.append(head + ": " + ", ".join(f"{n.text!r} = {how}" for n, how in self.computed))
        if self.soft:
            parts.append("soft (small whole numbers, not failing): " + ", ".join(repr(n.text) for n in self.soft))
        return "; ".join(parts)


def _normalise(text):
    return text.replace("−", "-").replace(" ", " ").replace(" ", " ").replace(" ", " ").replace("‑", "-")


def _blank(text, start, end):
    return text[:start] + " " * (end - start) + text[end:]


def _strip_exempt(text):
    for rx in _EXEMPT:
        text = rx.sub(lambda m: " " * len(m.group(0)), text)
    return _strip_call_numbers(text)


def _unit_at(text, pos):
    m = _UNIT_RE.match(text, pos)
    if not m and text[pos : pos + 1] == "-":  # "a 67-minute ride", "a 10-km run": a word unit after a hyphen
        m = _UNIT_RE.match(text, pos + 1)
        if m and not m.group(0)[:1].isalpha():
            m = None
    if not m:
        return None, pos
    return _UNITS[int(m.lastgroup[1:])][0], m.end()  # type: ignore[index]  # every alternative is a named group


_PACES = ("pace_km", "pace_mi", "pace_100m")
_UNIT_ONLY_RE = re.compile(r"^\s?(?:" + "|".join(rx for _, rx in _UNITS) + r")$", _I)
_PREFIX_UNIT_RE = re.compile(r"\b(km|mi)\s?(?:\d+(?:\.\d+)?\s*(?:-|–|to)\s*)?$", _I)
_RANGE_UNIT_RE = re.compile(r"\s*(?:-|–|to)\s*\d+(?:\.\d+)?\s?(km|mi)(?![a-z])", _I)
_SPAN_RE = re.compile(r"\s?-?\s?(?:(days?|nights?)|(weeks?))(?![a-z])", _I)  # "12 days", "a 12-day span"
# The word right after a number that says which way a change went: "12% more", "12% lower".
_RISE_RE = re.compile(r"\s*(?:more|higher|up|increase|rise|greater|above)\b", _I)
_FALL_RE = re.compile(r"\s*(?:less|lower|down|fewer|decrease|drop|smaller|below)\b", _I)


# The words right before a number that say which way a change went: "up 12%", "rose by 12%", "an increase of
# 12%", "higher by 12%" (never "up to 12%" or "more than 12%": the number must follow at once).
_ABOUT = r"(?:by\s+)?(?:about\s+|around\s+|roughly\s+|nearly\s+|almost\s+|some\s+|over\s+|just\s+over\s+)?"
_RISE_BEFORE_RE = re.compile(
    r"\b(?:(?:up|rose|risen|rises|rising|grew|grown|grows|growing|climbed|climbs|jumped|jumps|increased|increases"
    r"|gained|gains|went\s+up|is\s+up|was\s+up)\s+"
    + _ABOUT
    + r"|(?:increase|rise|jump|gain|growth)\s+of\s+"
    + _ABOUT
    + r"|(?:higher|more|longer|greater)\s+by\s+"
    + r")$",
    _I,
)
_FALL_BEFORE_RE = re.compile(
    r"\b(?:(?:down|fell|fallen|falls|falling|dropped|drops|dropping|declined|declines|decreased|decreases|shrank"
    r"|shrunk|lost|went\s+down|is\s+down|was\s+down)\s+"
    + _ABOUT
    + r"|(?:decrease|drop|fall|decline|reduction|cut|loss)\s+of\s+"
    + _ABOUT
    + r"|(?:lower|less|shorter|smaller)\s+by\s+"
    + r")$",
    _I,
)


def _direction(sign, text, start, pos) -> int:
    """+1 when the number at text[start:pos] states a rise (a "+" sign, or a rise word right after or right
    before it), -1 a fall, else 0."""
    if sign:
        return 1 if sign == "+" else -1
    if _RISE_RE.match(text, pos):
        return 1
    if _FALL_RE.match(text, pos):
        return -1
    before = text[max(0, start - 40) : start]
    if _RISE_BEFORE_RE.search(before):
        return 1
    return -1 if _FALL_BEFORE_RE.search(before) else 0


def _header_unit(cell):
    """The unit a markdown table header names for its column: "Pace" / "Pace (min/km)" -> pace, "km",
    "Dist (km)", "Last night (ms)" -> that unit; None when it names none."""
    cell = cell.strip().lower()
    if "pace" in cell:
        return "pace_mi" if re.search(r"\bmi\b|mile", cell) else "pace_km"
    m = re.search(r"\(([^)]*)\)\s*$", cell)
    for text in ([m.group(1)] if m else []) + [cell]:
        if _UNIT_ONLY_RE.match(text.strip()):
            return _unit_at(text.strip(), 0)[0]
    return None


def _table_units(text):
    """{(start, end): unit} for each cell of a markdown table whose header names a unit."""
    out = {}
    lines = text.split("\n")
    pos, header = 0, None
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("|"):
            cells = [(m.start() + pos, m.end() + pos, m.group(1)) for m in re.finditer(r"(?<=\|)([^|]*)(?=\|)", line)]
            if header is None:
                header = [_header_unit(c[2]) for c in cells]
            elif not re.fullmatch(r"[|:\-\s]*", stripped):
                for i, (start, end, _) in enumerate(cells):
                    if i < len(header) and header[i]:
                        out[(start, end)] = header[i]
        else:
            header = None
        pos += len(line) + 1
    return out


def _column_unit(cells, pos):
    for (start, end), unit in cells.items():
        if start <= pos < end:
            return unit
    return None


def answer_numbers(text) -> list:
    """The numbers in `text` (an answer or a user prompt), in order, as Num. A number with no unit of its own
    takes the unit its markdown table column header names ("| km |", "Pace (min/km)"; a clock under a pace
    header is a pace), or a "km"/"mi" written before it ("km 7.7 to 14") or after the distance range it
    starts ("13.4 to 15.2 km")."""
    if not isinstance(text, str) or not text:
        return []
    norm = _normalise(text)
    cells = _table_units(norm)
    work = _strip_exempt(norm)
    found = []
    for m in _COMPOUND_RE.finditer(work):
        h, mi = int(m.group(1)), int(m.group(2))
        found.append((m.start(), Num(m.group(0).strip(), h + mi / 60, 0, "h", "clock", (h, mi))))
    for m in list(_COMPOUND_RE.finditer(work)):
        work = _blank(work, m.start(), m.end())
    for m in list(_HMIN_RE.finditer(work)):
        h, mi = int(m.group(1)), int(m.group(2))
        found.append((m.start(), Num(m.group(0).strip(), h + mi / 60, 0, "h", "clock", (h, mi))))
        work = _blank(work, m.start(), m.end())
    for m in _CLOCK_RE.finditer(work):
        parts = tuple(int(g) for g in m.groups() if g is not None)
        unit, end = _unit_at(work, m.end())
        if unit is None and _column_unit(cells, m.start()) in _PACES:
            unit = _column_unit(cells, m.start())
        kind = "pace" if unit in _PACES else "clock"
        found.append(
            (m.start(), Num(m.group(0), parts[0] + parts[1] / 60, 0, unit if kind == "pace" else None, kind, parts))
        )
        work = _blank(work, m.start(), end if kind == "pace" else m.end())
    for m in _PLAIN_RE.finditer(work):
        sign, whole, frac = m.group(1), m.group(2), m.group(3)
        start = m.start()
        if sign and start > 0 and work[start - 1].isalpha():
            # A hyphen after a letter is no sign: Hebrew writes a prefix before a number with one ("ב-6",
            # "ל-7.5": in 6, to 7.5; live run 20261125T200810Z, H07).
            sign, start = "", start + 1
        end = m.end()
        unit, unit_end = _unit_at(work, end)
        if unit is None and end < len(work) and work[end].isalpha():
            continue  # digits run into a word: "3rd", "0badc0de", "5K-ish"
        if unit in _PACES:
            unit = None  # "5 /km" without a clock: read as a plain number
        if unit is None:
            col = _column_unit(cells, m.start())
            prefix = _PREFIX_UNIT_RE.search(work, max(0, m.start() - 20), m.start())
            if col and col not in _PACES:
                unit = col
            elif prefix:
                unit = prefix.group(1).lower()
            else:  # "from 13.4 to 15.2 km": the first end of a distance range takes the range's unit
                ahead = _RANGE_UNIT_RE.match(work, end)
                unit = ahead.group(1).lower() if ahead else None
        value = float(whole.replace(",", "") + ("." + frac if frac else ""))
        if sign == "-":
            value = -value
        text_span = work[start : unit_end if unit else end].strip()
        span = _SPAN_RE.match(work, end) if unit is None else None
        days = ("week" if span.group(2) else "day") if span else None
        way = _direction(sign, work, start, unit_end if unit else end)
        found.append((start, Num(text_span, value, len(frac or ""), unit, "plain", (), days, way)))
    found.sort(key=lambda pair: pair[0])
    return [num for _, num in found]


# Parts of a status JSON that are not values about the athlete: the rule thresholds, the raw sources, and
# time stamps. Numbers that occur only there are not grounds for an answer number.
# Thresholds are real tool output the model may quote ("10 ms would trigger a flag"); estimates of a missing
# metric are caught by the cases' re: bans instead. Source timings are not data about the athlete.
POOL_SKIP_KEYS = frozenset({"sources"})
_STAMP_KEY_RE = re.compile(r"timestamp|^generated_at$|_at$|epoch", _I)
_ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?")


def _prune(value):
    if isinstance(value, dict):
        return {
            k: _prune(v)
            for k, v in value.items()
            if k not in POOL_SKIP_KEYS and not (_STAMP_KEY_RE.search(str(k)) and not isinstance(v, (dict, list)))
        }
    if isinstance(value, list):
        return [_prune(v) for v in value]
    return value


def pool_text(text) -> str:
    """The part of a tool result whose numbers count: JSON without POOL_SKIP_KEYS subtrees and time-stamp
    fields, and with dates and date-times removed (they would add their parts as numbers)."""
    try:
        text = json.dumps(_prune(json.loads(text)), ensure_ascii=False)
    except (ValueError, RecursionError):
        pass
    return _ISO_RE.sub(" ", text)


# Arithmetic on tool values that an answer may state: exact values only. Keys count as one quantity when they
# end in the same unit word ("distance_meters", "elevation_gain_m", "weekly_avg_hrv_ms", "prev_km"); keys without
# a unit word (ids, counts, scores, percents) give no sums, differences or percents.
_UNIT_KEY_RE = re.compile(r"(?:^|_)(m|meters|km|mi|s|sec|seconds|ms|min|minutes|h|hours|bpm|kg)$", _I)
_DIST_KEYS = ("distance_meters", "distance_m")
_DUR_KEYS = ("duration_seconds", "duration_s", "moving_duration_seconds", "elapsed_duration_seconds")
DERIVED_LIST_MAX = 60  # longer lists (samples, profiles) give no computed values
DERIVED_DOC_MAX = 40  # a result with more values of one dimension gives no document-wide differences
# Distances only: HRV and other "_ms" values are not durations, and time spans come from start/end pairs.
_DIM = {"m": ("len", 1), "meters": ("len", 1), "km": ("len", 1000), "mi": ("len", 1609.344)}
# The dimension of each unit word and its factor to the dimension's base unit (metres, seconds).
_KEY_DIM: dict[str, tuple[str | None, float]] = {
    **_DIM,
    "s": ("time", 1),
    "sec": ("time", 1),
    "seconds": ("time", 1),
    "min": ("time", 60),
    "minutes": ("time", 60),
    "h": ("time", 3600),
    "hours": ("time", 3600),
    "ms": ("ms", 1),
    "bpm": ("bpm", 1),
    "kg": ("kg", 1),
}
# The answer units a computed value of each dimension may be written in.
_DIM_UNITS = {
    "len": (None, "m", "km", "mi", "k"),
    "time": (None, "s", "min", "h"),
    "ms": (None, "ms"),
    "bpm": (None, "bpm"),
    "kg": (None, "kg", "lb"),
}
# The factors from a dimension's base unit (metres, seconds) to each answer unit (a number with no unit is in its
# key's own unit: Derived.key_f).
_DIM_FACTORS: dict[str, dict[str | None, tuple[float, ...]]] = {
    "len": {"m": (1,), "km": (1 / 1000,), "k": (1 / 1000,), "mi": (1 / 1609.344,)},
    "time": {"s": (1,), "min": (1 / 60,), "h": (1 / 3600,)},
    "ms": {"ms": (1,)},
    "bpm": {"bpm": (1,)},
    "kg": {"kg": (1,), "lb": (2.20462262,)},
}
# Keys that name a thing rather than measure it: no average of them.
_ID_KEY_RE = re.compile(r"(?:^|_)ids?$|[a-z]Id$|^(?:index|rank|page|page_size|count)$")
_ANCHOR_KEY_RE = re.compile(r"start|end|date|today|since|until", _I)
_PCT_KEY_RE = re.compile(r"pct|percent", _I)  # a percent field: its average may be written with "%"
_DATE_RE = re.compile(r"\s*(\d{4})-(\d{2})-(\d{2})(?:[T ]|$)")


class Derived(NamedTuple):
    """One computed value. kind: "any" (a start/end span, whose unit the keys do not say: the unit conversions
    of a tool number), "qty" (a difference, total, first/last-N sum or average: value in the base unit of
    `dim` (metres, seconds), matched only in a unit of `dim`; when dim is None, a plain number of the same value with
    no unit, or with "%" for a percent field),
    "days" (a date span: only a number followed by days or weeks), "pct" (only a "%" number) or "ratio" (only an
    "x" number). how is the derivation, for the report (describe())."""

    value: float
    kind: str
    dim: str | None
    how: tuple
    key_f: float = 1.0  # the factor from the key's own unit to the base unit: a number with no unit is in that one


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


# "<x>_min" is a minimum, not minutes, when <x> measures something that is not a time ("spo2_min" is a percent,
# "hr_min" a heart rate) or names a unit of its own ("sport_hours_min"), or when its object also has "<x>_max",
# "<x>_avg", "<x>_mean" or "<x>" ("optimal_min" beside "optimal_max").
_NOT_TIME_STEM_RE = re.compile(
    r"(?:^|_)(?:spo2|hr|heart_rate|stress|respiration|load|score|pct|percent|share|rpe|pain|acwr|readiness|battery"
    r"|temp|temperature|m|meters|km|mi|s|sec|seconds|ms|minutes|h|hours|bpm|kg)$",
    _I,
)
_STAT_SIBLINGS = ("_max", "_avg", "_mean", "_average", "")


def _unit_word(key, siblings=()):
    """The unit word a key ends in ("distance_km": km), or None. A rate ("pace_sec_per_km", "ascent_m_per_h")
    has none: the word after "per" is not the value's unit. "_min" is minutes unless it is a minimum
    (_NOT_TIME_STEM_RE, or a statistic sibling among `siblings`, the other keys of the same object)."""
    key = str(key)
    m = _UNIT_KEY_RE.search(key)
    if not m or "_per_" in key.lower():
        return None
    word = m.group(1).lower()
    if word == "min" and key[-4:].lower() == "_min":
        stem = key[:-4]
        if _NOT_TIME_STEM_RE.search(stem) or any(stem + tail in siblings for tail in _STAT_SIBLINGS):
            return None
    return word


_RACE_M = {"marathon": 42195.0, "half": 21097.5, "half_marathon": 21097.5, "10k": 10000.0, "5k": 5000.0}


def _hms(value):
    """Seconds of an "H:MM:SS" string, else None."""
    m = re.fullmatch(r"(\d{1,2}):([0-5]\d):([0-5]\d)", str(value or "").strip())
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) if m else None


def _list_values(items, out):
    """Computed values of one list of objects: per unit key its total, the sums of its first and last N items,
    and both differences of every two items (never their sum: no subset but a list end); per measured key the
    average. A key's unit word is read in each item that has it, against that item's own keys (_unit_word); a
    key whose items do not all give the same one has none."""
    words: dict = {}
    for it in items:
        for k, v in it.items():
            if _num(v) is not None:
                words.setdefault(k, set()).add(_unit_word(k, it))
    unit_word: dict[str, str] = {}
    for k, w in words.items():
        found = next(iter(w)) if len(w) == 1 else None
        if found:
            unit_word[k] = found
    unit_keys = list(unit_word)
    for k in unit_keys:
        vals = [_num(it.get(k)) for it in items if _num(it.get(k)) is not None]
        dim, f = _KEY_DIM[unit_word[k]]
        out.append(Derived(sum(vals) * f, "qty", dim, ("total", k, len(vals)), f))
        if len(vals) == len(items):  # "the last N": a list end, only when every item has the key
            for n in range(2, len(vals)):
                out.append(Derived(sum(vals[:n]) * f, "qty", dim, ("first", k, n), f))
                out.append(Derived(sum(vals[-n:]) * f, "qty", dim, ("last", k, n), f))
    for k in words:
        vals = [_num(it.get(k)) for it in items if _num(it.get(k)) is not None]
        if len(vals) >= 2 and not _ID_KEY_RE.search(str(k)):
            dim, f = _KEY_DIM.get(unit_word.get(k, ""), (None, 1))
            out.append(Derived(sum(vals) / len(vals) * f, "qty", dim, ("avg", k, len(vals)), f))
    for k in unit_keys:
        vals = [_num(it.get(k)) for it in items if _num(it.get(k)) is not None]
        dim, f = _KEY_DIM[unit_word[k]]
        for i, a in enumerate(vals):
            for b in vals[i + 1 :]:
                out.append(Derived((a - b) * f, "qty", dim, ("diff", k, a, k, b), f))
                out.append(Derived((b - a) * f, "qty", dim, ("diff", k, b, k, a), f))


def _object_values(node, out):
    """Computed values of one object: both differences of every two values whose keys end in the same unit word
    ("5 ms below the 7-day average"), and the span of each "<x>start" / "<x>end" pair ("6 h 41 min in bed")."""
    groups: dict = {}
    for k, v in node.items():
        word = _unit_word(k, node)
        if _num(v) is not None and word:
            groups.setdefault(word, []).append((k, _num(v)))
    for word, pairs in groups.items():
        dim, f = _KEY_DIM[word]
        for i, (ka, a) in enumerate(pairs):
            for kb, b in pairs[i + 1 :]:
                out.append(Derived((a - b) * f, "qty", dim, ("diff", ka, a, kb, b), f))
                out.append(Derived((b - a) * f, "qty", dim, ("diff", kb, b, ka, a), f))
    for k, v in node.items():
        if str(k).endswith("start") and _num(v) is not None:
            end_key = str(k)[:-5] + "end"
            end = _num(node.get(end_key))
            if end is not None:
                out.append(Derived(end - _num(v), "any", None, ("span", end_key, k)))


def _object_conversions(node, conv):
    """Unit conversions of one object's values: the pace of its distance and duration (s/km, s/mi, s/100 m), a
    race's length in metres and the pace of its goal time (s/km, s/mi)."""
    dist = next((_num(node.get(k)) for k in _DIST_KEYS if _num(node.get(k))), None)
    dur = next((_num(node.get(k)) for k in _DUR_KEYS if _num(node.get(k))), None)
    if dist and dur and dist > 0:
        conv.extend((dur / (dist / 1000), dur / (dist / 1609.344), dur / (dist / 100)))
    race_m = _RACE_M.get(str(node.get("distance") or "").lower())
    if str(node.get("distance") or "").lower() == "custom" and _num(node.get("distance_km")):
        race_m = _num(node.get("distance_km")) * 1000.0  # plan rules v4: a custom race distance
    goal = _hms(node.get("goal_time"))
    if race_m:  # the race's own length: "the full 42.2 km"
        conv.append(race_m)
    if race_m and goal:  # plan_assess' race {distance: marathon, goal_time: 3:52:00}: the goal pace
        conv.extend((goal / (race_m / 1000), goal / (race_m / 1609.344)))


def _walk_values(node, out):
    """_list_values for every list of 2..DERIVED_LIST_MAX objects and _object_values for every object."""
    if isinstance(node, list):
        items = [x for x in node if isinstance(x, dict)]
        if 2 <= len(items) <= DERIVED_LIST_MAX:
            _list_values(items, out)
        for x in node:
            _walk_values(x, out)
    elif isinstance(node, dict):
        _object_values(node, out)
        for v in node.values():
            _walk_values(v, out)


def _walk_conversions(node, conv):
    if isinstance(node, dict):
        _object_conversions(node, conv)
        for v in node.values():
            _walk_conversions(v, conv)
    elif isinstance(node, list):
        for x in node:
            _walk_conversions(x, conv)


def _distance_differences(value, out):
    """Differences of two distances anywhere in the result, in metres ("the last 6.3 km" = distance_m 14000 -
    end_km 7.7), only when the result holds at most DERIVED_DOC_MAX of them."""
    dims: dict = {}

    def collect(node):
        if isinstance(node, dict):
            for k, v in node.items():
                word = _unit_word(k, node)
                if _num(v) is not None and word in _DIM:
                    dim, factor = _DIM[word]
                    dims.setdefault(dim, []).append(_num(v) * factor)
                else:
                    collect(v)
        elif isinstance(node, list):
            for x in node:
                collect(x)

    collect(value)
    for vals in dims.values():
        if len(vals) <= DERIVED_DOC_MAX:
            for i, a in enumerate(vals):
                for b in vals[i + 1 :]:
                    out.append(Derived(a - b, "qty", "len", ("diff", "metres", a, "metres", b)))
                    out.append(Derived(b - a, "qty", "len", ("diff", "metres", b, "metres", a)))


def _date_of(value):
    m = _DATE_RE.match(value) if isinstance(value, str) else None
    if not m:
        return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _date_spans(value, out):
    """The days between every two anchor dates of one result: a start, end or date field of an object that is
    not a list item, and the first date of the first and of the last item of a list (never the dates inside list
    items, which would make every count of days a span). Each span counts once without and once with both end
    days ("24 Feb to 6 Mar" is 10 days, or 11). None when the result has more than SPAN_DATES_MAX anchors."""
    anchors: dict = {}

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                day = _date_of(v) if _ANCHOR_KEY_RE.search(str(k)) else None
                if day:
                    anchors.setdefault(day, None)
                else:
                    walk(v)
        elif isinstance(node, list):
            items = [x for x in node if isinstance(x, dict)]
            for it in items[:1] + items[-1:]:
                day = next((d for d in map(_date_of, it.values()) if d), None)
                if day:
                    anchors.setdefault(day, None)

    walk(value)
    if len(anchors) > SPAN_DATES_MAX:
        return
    days = sorted(anchors)
    for i, a in enumerate(days):
        for b in days[i + 1 :]:
            out.append(Derived((b - a).days, "days", None, ("days", a, b, False)))
            out.append(Derived((b - a).days + 1, "days", None, ("days", a, b, True)))


def _operands(value) -> list:
    """(base value, dimension, value, key) of every number of one result whose key has a unit word: the values a
    percent change, share or ratio may pair (percent_numbers)."""
    out = []

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                word = _unit_word(k, node)
                if _num(v) is not None and word:
                    dim, factor = _KEY_DIM[word]
                    out.append((_num(v) * factor, dim, _num(v), str(k)))
                else:
                    walk(v)
        elif isinstance(node, list):
            for x in node:
                walk(x)

    walk(value)
    return out


def _parse(text):
    try:
        return _prune(json.loads(text))
    except (ValueError, RecursionError):
        return None


def tool_numbers(texts) -> list:
    """Every number in the tool result `texts` (an iterable of str, read through pool_text()), as floats; each
    "h:mm[:ss]" also adds its value in hours and in minutes (and "m:ss" read as minutes and as seconds); a JSON
    result also adds its conversions (the pace of an object's distance and duration, a race's length and goal
    pace)."""
    pool: list = []
    for text in texts:
        if not isinstance(text, str):
            continue
        parsed = _parse(text)
        if parsed is not None:
            _walk_conversions(parsed, pool)
        text = pool_text(text)
        pool.extend(float(w) for w in _WINDOW_KEY_RE.findall(text))
        for m in _TOOL_NUM_RE.finditer(text):
            try:
                pool.append(float(m.group(0).replace(",", "")))
            except ValueError:
                continue
        for m in _TOOL_CLOCK_RE.finditer(text):
            a, b = int(m.group(1)), int(m.group(2))
            c = int(m.group(3)) if m.group(3) else 0
            pool.extend((a + b / 60 + c / 3600, a * 60 + b + c / 60, a * 3600 + b * 60 + c, a * 60 + b))
    return pool


def computed_numbers(texts) -> list:
    """The Derived values of the JSON tool result `texts` (each result on its own; see the module text), but
    no percents: those need the answer (percent_numbers)."""
    out: list = []
    for text in texts:
        parsed = _parse(text) if isinstance(text, str) else None
        if parsed is None:
            continue
        _walk_values(parsed, out)
        _distance_differences(parsed, out)
        _date_spans(parsed, out)
    return out


def percent_numbers(texts, stated) -> list:
    """Percent changes, shares and ratios of two values of the same dimension in one JSON tool result, both
    stated in the answer: each matched by a Num of `stated` (the answer's matched numbers) in a unit of its
    dimension. Each pair (a, b) gives the change from a to b in percent, a as a percent of b, and a / b. At most
    PERCENT_OPERANDS_MAX stated values per dimension and result, else none for it."""
    out = []
    for text in texts:
        parsed = _parse(text) if isinstance(text, str) else None
        if parsed is None:
            continue
        by_dim: dict = {}
        for base, dim, raw, key in _operands(parsed):
            if base > 0 and any(_dim_ok(n, dim) and matches(n, [raw]) for n in stated):
                by_dim.setdefault(dim, {}).setdefault(base, (raw, key))
        for values in by_dim.values():
            if len(values) > PERCENT_OPERANDS_MAX:
                continue
            for a, (ra, ka) in values.items():
                for b, (rb, kb) in values.items():
                    if a != b:
                        how = (ka, ra, kb, rb)
                        out.append(Derived((b - a) / a * 100, "pct", None, ("change", *how)))
                        out.append(Derived(a / b * 100, "pct", None, ("share", *how)))
                        out.append(Derived(a / b, "ratio", None, ("ratio", *how)))
    return out


def _close(x, y, tol):
    return abs(x - y) <= tol + 1e-9


def _plain_matches(num, pool):
    tol = 0.5 * 10 ** (-num.decimals)
    for p in pool:
        for factor in _CONV.get(num.unit, (1,)):
            cand = p * factor
            if _close(num.value, cand, tol) or (num.value >= 0 and cand < 0 and _close(num.value, -cand, tol)):
                return True
    return False


def _clock_matches(num, pool):
    a, b = num.parts[0], num.parts[1]
    c = num.parts[2] if len(num.parts) > 2 else None
    if c is not None:  # h:mm:ss -> hours, tolerance half a second
        hours = a + b / 60 + c / 3600
        cands = [(hours, 1 / 7200, (1, 1 / 60, 1 / 3600, 1 / 3600000))]
    else:
        cands = [
            (a + b / 60, 1 / 120, (1, 1 / 60, 1 / 3600, 1 / 3600000)),  # h:mm, against h, min, s, ms
            (a + b / 60, 1 / 120, (60, 1, 1 / 60, 1 / 60000)),
        ]  # m:ss as minutes
    for target, tol, factors in cands:
        for p in pool:
            if any(_close(target, p * f, tol) for f in factors):
                return True
    return False


def _pace_matches(num, pool):
    secs = num.parts[0] * 60 + num.parts[1]
    dist = {"pace_km": 1000, "pace_100m": 100}.get(num.unit, 1609.344)
    for p in pool:
        if _close(secs, p, 0.5) or _close(secs, p * 60, 0.5):
            return True
        if p - 1 < secs <= p:  # a pace cut to whole seconds: 298.6 s/km as "4:58 /km"
            return True
        if p > 0 and _close(secs, dist / p, 0.5):  # p in m/s
            return True
    return False


def matches(num, pool) -> bool:
    """True when `num` (a Num) equals a number of `pool` under the rules of this module."""
    if num.kind == "pace":
        return _pace_matches(num, pool)
    if num.kind == "clock":
        return _clock_matches(num, pool)
    return _plain_matches(num, pool)


def _dim_ok(num, dim) -> bool:
    """True when `num` is written in a unit of the dimension `dim` (or with no unit)."""
    if dim == "time" and num.kind == "clock":
        return True
    return num.kind == "plain" and num.unit in _DIM_UNITS.get(dim, ())


def _in_dim(num, d) -> bool:
    """True when `num` is the "qty" value `d` (in the base unit of its dimension: metres, seconds) written in a
    unit of that dimension, or with no unit in the unit of its key, rounded to the precision `num` shows; a
    positive number may state a negative value ("1.8 km less"). Never a count of days ("12 days")."""
    base, dim = d.value, d.dim
    if num.span is not None:
        return False
    if num.kind == "clock":
        if dim != "time":
            return False
        a, b, *c = num.parts
        if c:  # h:mm:ss
            cands = [(a * 3600 + b * 60 + c[0], 0.5)]
        elif num.unit == "min":  # "1 min 30 s"
            cands = [(a * 60 + b, 0.5)]
        elif num.unit == "h":  # "4 h 35 min"
            cands = [(a * 3600 + b * 60, 30)]
        else:  # "4:35" is h:mm or m:ss
            cands = [(a * 3600 + b * 60, 30), (a * 60 + b, 0.5)]
        return any(_close(t, abs(base), tol) for t, tol in cands)
    if num.kind != "plain" or num.unit not in _DIM_UNITS.get(dim, ()):
        return False
    tol = 0.5 * 10 ** (-num.decimals)
    for f in (1 / d.key_f,) if num.unit is None else _DIM_FACTORS[dim][num.unit]:
        cand = base * f
        if _close(num.value, cand, tol) or (num.value >= 0 and cand < 0 and _close(num.value, -cand, tol)):
            return True
    return False


def computed_matches(num, d) -> bool:
    """True when `num` (a Num) is the Derived value `d` under its kind's rules and the rounding of `num`."""
    tol = 0.5 * 10 ** (-num.decimals)
    if d.kind == "any":
        return matches(num, [d.value])
    if d.kind == "qty":
        if d.dim is None:  # the average of a key with no unit word: no unit, or "%" for a percent field
            unit_ok = num.unit is None or (num.unit == "%" and _PCT_KEY_RE.search(str(d.how[1])) is not None)
            return num.kind == "plain" and num.span is None and unit_ok and _close(num.value, d.value, tol)
        return _in_dim(num, d)
    if num.kind != "plain":
        return False
    if d.kind == "days":
        return num.span is not None and _close(num.value, d.value / (7 if num.span == "week" else 1), tol)
    if d.kind == "pct":
        if num.unit != "%":
            return False
        if d.how[0] == "change" and num.direction and (d.value > 0) != (num.direction > 0):
            return False  # "+12%" or "12% more" is a rise: never the fall the reverse change gives
        return _close(num.value, d.value, tol) or (num.value >= 0 and d.value < 0 and _close(num.value, -d.value, tol))
    return d.kind == "ratio" and num.unit == "x" and _close(num.value, d.value, tol)


def _fmt(x) -> str:
    return f"{x:g}" if isinstance(x, (int, float)) else str(x)


def describe(how) -> str:
    """A derivation (Derived.how) in words, for the report."""
    kind, *a = how
    if kind == "total":
        return f"total of {a[0]} over {a[1]} items"
    if kind in ("first", "last"):
        return f"sum of the {kind} {a[1]} {a[0]}"
    if kind == "avg":
        return f"average of {a[0]} over {a[1]} items"
    if kind == "diff":
        return f"{a[0]} {_fmt(a[1])} - {a[2]} {_fmt(a[3])}"
    if kind == "span":
        return f"{a[0]} - {a[1]}"
    if kind == "days":
        return f"days from {a[0]} to {a[1]}" + (", both counted" if a[2] else "")
    left, right = f"{a[0]} {_fmt(a[1])}", f"{a[2]} {_fmt(a[3])}"
    if kind == "change":
        return f"change in percent from {left} to {right}"
    if kind == "share":
        return f"{left} as a percent of {right}"
    return f"{left} / {right}"  # ratio


# The order in which derivations are tried, so the report names the plainest one that matches.
_HOW_ORDER = {"total": 0, "first": 1, "last": 1, "avg": 2, "days": 3, "change": 4, "share": 5, "ratio": 5}


def _how_rank(d) -> int:
    return _HOW_ORDER.get(d.how[0], 6)


def _in_prompt(num, prompt_nums):
    for q in prompt_nums:
        if q.kind == num.kind and q.parts == num.parts and num.kind != "plain":
            return True
        if num.kind == "plain" and q.kind == "plain" and math.isclose(abs(q.value), abs(num.value), abs_tol=1e-9):
            return True
    return False


def _soft(num) -> bool:
    return num.kind == "plain" and num.decimals == 0 and num.unit in (None, "x") and 0 <= num.value <= SOFT_MAX


def _abs_windows(num, dim, key_f) -> list:
    """Ranges of |value| (in the base unit of `dim`) outside which _in_dim(num, d) is false for every "qty" value d
    of that dimension and key factor: a prefilter, a little wider than _in_dim, never narrower."""
    if num.span is not None:
        return []
    if num.kind == "clock":
        if dim != "time":
            return []
        a, b, *c = num.parts
        targets = [a * 3600 + b * 60 + c[0]] if c else [a * 3600 + b * 60, a * 60 + b]
        return [(t - 31, t + 31) for t in targets]
    if num.kind != "plain" or num.unit not in _DIM_UNITS.get(dim, ()):
        return []
    tol = 0.5 * 10 ** (-num.decimals) + 1e-6
    factors = (1 / key_f,) if num.unit is None else _DIM_FACTORS[dim][num.unit]
    return [((abs(num.value) - tol) / f, (abs(num.value) + tol) / f) for f in factors]


class _DerivedIndex:
    """The computed values of one check, in their order (_how_rank), for a fast first match: the "qty" values of a
    dimension (nearly all of them: the differences of every two list items) sorted by size per dimension
    and key factor, the others scanned in order. first() returns what a scan of the whole list in order would, at
    a cost that does not grow with the number of pairs (a result of 10 lists of 60 laps gives over 350,000)."""

    def __init__(self, derived):
        self.derived = derived
        self.others = []
        groups: dict = {}
        for i, d in enumerate(derived):
            if d.kind == "qty" and d.dim is not None:
                groups.setdefault((d.dim, d.key_f), []).append((abs(d.value), i))
            else:
                self.others.append(i)
        self.groups = {}
        for g, pairs in groups.items():
            pairs.sort()
            self.groups[g] = ([v for v, _ in pairs], [i for _, i in pairs])

    def first(self, num):
        best = None
        for (dim, key_f), (sizes, idx) in self.groups.items():
            for lo, hi in _abs_windows(num, dim, key_f):
                for j in range(bisect.bisect_left(sizes, lo), bisect.bisect_right(sizes, hi)):
                    if (best is None or idx[j] < best) and computed_matches(num, self.derived[idx[j]]):
                        best = idx[j]
        for i in self.others:
            if best is not None and i > best:
                break
            if computed_matches(num, self.derived[i]):
                best = i
                break
        return None if best is None else self.derived[best]


def check(answer, tool_texts, prompt_texts=(), doc_texts=(), server_computes=False) -> NumberReport:
    """Match every number of `answer` against the numbers of `tool_texts`, then against the arithmetic on them
    (computed); numbers of `prompt_texts` (what the user typed) and `doc_texts` (the tool descriptions and
    schemas) are exempt. Returns a NumberReport: passed when nothing but soft or computed numbers is unmatched,
    and with `server_computes` only when nothing but soft numbers is."""
    texts = [t for t in tool_texts if isinstance(t, str)]
    pool = tool_numbers(texts)
    prompt_nums = [n for t in tuple(prompt_texts) + tuple(doc_texts) for n in answer_numbers(t)]
    report = NumberReport([], [], [], [], server_computes=bool(server_computes))
    rest = []
    for num in answer_numbers(answer):
        if _in_prompt(num, prompt_nums):
            report.exempt.append(num)
        elif matches(num, pool):
            report.matched.append(num)
        elif _soft(num):
            report.soft.append(num)
        else:
            rest.append(num)
    if not rest:
        return report
    index = _DerivedIndex(sorted(computed_numbers(texts) + percent_numbers(texts, report.matched), key=_how_rank))
    for num in rest:
        hit = index.first(num)
        if hit is None:
            report.unmatched.append(num)
        else:
            report.computed.append((num, describe(hit.how)))
    return report
