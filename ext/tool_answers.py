"""What launch.py's server adds to upstream's tools: description notes and answer additions; and what it adds to
a failed call of the two tools that log what the athlete says (not_stored()).

ReadOnlyFastMCP.add_tool() (launch.read_only_server_class) ends the description of each tool in TOOL_NOTES
with its note, and call_tool() hands every successful upstream answer to clean_texts(): text_hygiene's clean,
then the fields of ANSWER_ADDITIONS. Standard library, text_hygiene, daily_status's fixed texts and
weekly_status's sleep rule only.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging

import daily_status
import status_common as sc
import text_hygiene
import tool_errors
import weekly_status

# --- Description notes for upstream tools ---------------------------------------------------------------------
# What upstream's answers leave unclear, said where the model reads it (claude.ai may not deliver server
# instructions; not verified: docs/claude-surface-check.md).
# add_tool() ends the description with "\n\n" + the note, before the free-text note. Short: a noted description
# stays under the 2,048 characters Claude Code kept before v2.1.296.
_ACUTE_BAND_NOTE = (
    "optimal_chronic_load_min/max is the band for acute load (also given as "
    "optimal_acute_load_min/max), not a target for chronic load."
)
_LOCAL_START_NOTE = (
    "Note: start_time is local time, not GMT. To review several runs or other activities, these rows and one "
    "compare_periods call are enough; analyze_activity is for one."
)
TOOL_NOTES = {
    "get_training_status": (
        "Note: " + _ACUTE_BAND_NOTE + " Garmin's load_ratio (the ACWR) may be cut to one "
        "decimal; get_daily_status computes it from the loads to two."
    ),
    "get_training_load_trend": (
        "Note: " + _ACUTE_BAND_NOTE + " Garmin's acwr may be cut to one decimal; "
        "get_daily_status computes it from the loads to two."
    ),
    "get_progress_summary_between_dates": (
        "Note: sum/avg/min/max are in Garmin's raw unit, named in unit: cm for distance and elevationGain, ms "
        "for duration and movingDuration. The *_m and *_s fields are the same values in meters and seconds; "
        "for calories, *_rounded are whole kcal."
    ),
    "get_body_battery": "Note: event start_time is GMT, not local time.",
    "get_activity_splits": "Note: lap and length start_time is GMT, not local time.",
    "get_activities": _LOCAL_START_NOTE,
    "get_activities_by_date": _LOCAL_START_NOTE,
    "get_training_readiness": "Note: timestamp is local time, not GMT.",
    "get_sleep_summary_range": (
        "Note: averages holds the server's own averages, for the range and per 7 days back from end_date: give those "
        "and compute none. One call is enough, also for a month: get no weekly status for it."
    ),
    "get_vo2max_trend": (
        "Note: by default returns one sport only, named in sport: running when the range has any running reading, "
        "else cycling. The running VO2max is also vo2_max in get_training_status."
    ),
    "get_lactate_threshold": (
        "Note: functional_threshold_power_watts is the threshold power of the sport in sport. "
        "With sport RUNNING it is running power (also given as running_threshold_power_watts), "
        "not a cycling FTP: get_cycling_ftp has that."
    ),
}


# --- Answer additions for upstream tools ----------------------------------------------------------------------
# Upstream's answers are not this repo's public API (docs/updates.md), so fields are added where an answer is
# easy to misread: never removed or renamed, and only when absent (an upstream fix is not doubled). Only
# get_personal_record's wrong names and values are replaced (_name_records). One function
# per tool: it gets the parsed answer and returns the object to dump, or None for "unchanged". It runs after
# text_hygiene's clean, on successful answers only; an unexpected shape, or any exception, keeps the answer.

# get_progress_summary_between_dates: Garmin's fitnessstats sums are centimeters and milliseconds (live:
# a running sum 3,504,354 for 35,043.5 m, 11,748,244 for 11,748.2 s); upstream converts calories only, unrounded.
_PROGRESS_UNITS = {
    "distance": ("cm", "_m", 100),
    "elevationGain": ("cm", "_m", 100),
    "duration": ("ms", "_s", 1000),
    "movingDuration": ("ms", "_s", 1000),
    "calories": ("kcal", "_rounded", None),
}
_PROGRESS_STATS = ("sum", "avg", "min", "max")


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _whole(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _with_after(mapping, after, extra):
    """A copy of dict `mapping` with the absent keys of `extra` placed right after key `after` (at the end
    when `after` is missing); None when nothing is added."""
    extra = {k: v for k, v in extra.items() if k not in mapping}
    if not extra:
        return None
    if after not in mapping:
        return {**mapping, **extra}
    out = {}
    for key, value in mapping.items():
        out[key] = value
        if key == after:
            out.update(extra)
    return out


def _add_progress_units(obj):
    """unit after metric, and converted copies of sum/avg/min/max in each activity type."""
    if not isinstance(obj, dict) or "unit" in obj or obj.get("metric") not in _PROGRESS_UNITS:
        return None
    by_type = obj.get("stats_by_activity_type")
    if not isinstance(by_type, dict):
        return None
    unit, suffix, factor = _PROGRESS_UNITS[obj["metric"]]
    types = {}
    for sport, stats in by_type.items():
        if not isinstance(stats, dict):
            return None
        copies = {}
        for key in _PROGRESS_STATS:
            value = stats.get(key)
            if value is None:
                continue
            if not _number(value):
                return None
            copies[key + suffix] = round(value) if factor is None else round(value / factor, 1)
        types[sport] = _with_after(stats, "max", copies) or stats
    return _with_after({**obj, "stats_by_activity_type": types}, "metric", {"unit": unit})


def _acute_band(entry):
    """optimal_acute_load_min/max (the same values) after optimal_chronic_load_max; None when not there."""
    if not isinstance(entry, dict):
        return None
    extra = {
        f"optimal_acute_load_{end}": entry[f"optimal_chronic_load_{end}"]
        for end in ("min", "max")
        if f"optimal_chronic_load_{end}" in entry
    }
    if not extra:
        return None
    after = "optimal_chronic_load_max" if "optimal_chronic_load_max" in entry else "optimal_chronic_load_min"
    return _with_after(entry, after, extra)


def _add_acute_band_trend(obj):
    if not isinstance(obj, dict) or not isinstance(obj.get("trend"), list):
        return None
    trend = [_acute_band(e) or e for e in obj["trend"]]
    if all(new is old for new, old in zip(trend, obj["trend"])):
        return None
    return {**obj, "trend": trend}


# get_lactate_threshold (the latest values): upstream calls the value of Garmin's threshold power record
# functional_threshold_power_watts whatever the record's sport, and the record is often a running one (live: 345 W
# with sport RUNNING, an FTP far above the rider's), which reads as a cycling FTP.
def _running_threshold_power(obj):
    """running_threshold_power_watts (the same value) after functional_threshold_power_watts when sport is
    RUNNING; None for any other sport or shape (the history answer has no sport)."""
    if not isinstance(obj, dict) or not isinstance(obj.get("sport"), str) or obj["sport"].strip().upper() != "RUNNING":
        return None
    power = obj.get("functional_threshold_power_watts")
    if not _number(power):
        return None
    return _with_after(obj, "functional_threshold_power_watts", {"running_threshold_power_watts": power})


# get_personal_record: upstream's names by Garmin's typeId are its own estimate, and some are wrong. Checked against the
# activities the records came from: 10 is the ride's best 20-minute power to the watt; 20, 23 and 25 are the best 400, 1,000
# and 1,500 m of their swims, rests included, to the tenth of a second; 22 is close to the best 750 m (within 1%), so it
# is said as likely. 19 and 21 have no checked record, and 20 shows that their names cannot be right as they stand.
# typeId: (upstream's wrong name, the name served, the unit of raw_value, a note or None)
RECORD_NAMES = {
    10: ("Fastest 100K Cycling", "Best 20-Minute Power Cycling", "W", None),
    19: ("Fastest 400m Pool Swim", "Pool Swim Record (typeId=19)", "s", "The distance is not known: do not name one."),
    20: ("Fastest 500m Pool Swim", "Fastest 400m Pool Swim", "s", None),
    21: ("Fastest 800m Pool Swim", "Pool Swim Record (typeId=21)", "s", "The distance is not known: do not name one."),
    22: ("Fastest 1500m Pool Swim", "Fastest 750m Pool Swim", "s", "The distance is likely, not certain."),
    23: ("Fastest 1 Mile Pool Swim", "Fastest 1000m Pool Swim", "s", None),
    25: ("Unknown Record (typeId=25)", "Fastest 1500m Pool Swim", "s", None),
}


def _record_value(raw, unit):
    """raw_value as text: whole watts, or m:ss / h:mm:ss with the seconds cut as upstream cuts them."""
    if unit == "W":
        return f"{round(raw)} W"
    minutes, seconds = divmod(int(raw), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


def _name_records(records):
    """Each record of RECORD_NAMES under its right name, with its value and, when needed, a note. A record that upstream
    names in another way than the wrong name (its own fix) stays as it is; None when nothing changes."""
    if not isinstance(records, list):
        return None
    named = []
    for record in records:
        row = (
            RECORD_NAMES.get(record["type_id"]) if isinstance(record, dict) and _whole(record.get("type_id")) else None
        )
        if row and record.get("record_type") == row[0] and _number(record.get("raw_value")):
            _, name, unit, note = row
            record = {**record, "record_type": name, "value": _record_value(record["raw_value"], unit)}
            record = _with_after(record, "record_type", {"note": note} if note else {}) or record
        named.append(record)
    return None if named == records else named


# get_sleep_summary_range: upstream gives the nights only, so a question about weeks of sleep took three weekly reports more
# to get an average (1.4.9). The figures are weekly_status's own (sleep_section), so both tools give one week one average.
_WEEK_DAYS = 7


def _sleep_figures(nights, start, end):
    """weekly_status's sleep section over the nights from `start` to `end`, after the two dates."""
    inside = [figures for day, figures in nights if start <= day <= end]
    return {"start": start.isoformat(), "end": end.isoformat(), **weekly_status.sleep_section(inside)}


def _add_sleep_averages(obj):
    """averages after nights_returned: `range`, every night, and `weeks`, 7 days each counted back from end_date, oldest
    first (the oldest may be shorter: its `start` says so). Only a range longer than 7 days has weeks. A night with no
    sleep time is left out, as the weekly status does; one that cannot be read leaves the whole answer as it is."""
    if not isinstance(obj, dict) or not isinstance(obj.get("nights"), list):
        return None
    start, end = (dt.date.fromisoformat(obj[key]) for key in ("start_date", "end_date"))
    nights = []
    for night in obj["nights"]:
        raw = night.get("sleep_seconds")
        seconds = sc.num(raw)
        if seconds is None and raw is not None:
            return None
        if seconds and seconds > 0:
            figures = {"hours": seconds / 3600, "score": sc.num(night.get("sleep_score"))}
            nights.append((dt.date.fromisoformat(night["date"]), figures))
    if not nights:
        return None
    averages = {"range": _sleep_figures(nights, start, end)}
    if (end - start).days >= _WEEK_DAYS:
        weeks: list = []
        last = end
        while last >= start:
            first = max(start, last - dt.timedelta(days=_WEEK_DAYS - 1))
            weeks.insert(0, _sleep_figures(nights, first, last))
            last = first - dt.timedelta(days=1)
        averages["weeks"] = weeks
    return _with_after(obj, "nights_returned", {"averages": averages})


ANSWER_ADDITIONS = {
    "get_personal_record": _name_records,
    "get_sleep_summary_range": _add_sleep_averages,
    "get_progress_summary_between_dates": _add_progress_units,
    "get_training_status": _acute_band,
    "get_training_load_trend": _add_acute_band_trend,
    "get_lactate_threshold": _running_threshold_power,
}


def add_to_answer(name, text):
    """`text` (a cleaned upstream answer of tool `name`) with ANSWER_ADDITIONS' fields, dumped as
    text_hygiene.clean_tool_answer dumps (ensure_ascii; indent=2 when the text has a newline, else compact).
    Unchanged for a tool without a row, a text that is not a JSON object or list, an unexpected shape, or any failure."""
    add = ANSWER_ADDITIONS.get(name)
    if add is None or not isinstance(text, str) or not text.lstrip(" \t\n\r").startswith(("{", "[")):
        return text
    try:
        new = add(json.loads(text))
        if new is None:
            return text
        style = {"indent": 2} if "\n" in text else {"separators": (",", ":")}
        return json.dumps(new, ensure_ascii=True, **style)
    except Exception:  # noqa: BLE001 - an addition never costs the answer
        return text


def clean_texts(texts, name=None):
    """text_hygiene.clean_tool_answer() of each str in `texts`; None entries (blocks that are no text) stay None.
    The first block, the answer itself, then gets tool `name`'s ANSWER_ADDITIONS (add_to_answer)."""
    cleaned = [None if t is None else text_hygiene.clean_tool_answer(t) for t in texts]
    if cleaned and cleaned[0] is not None and name in ANSWER_ADDITIONS:
        cleaned[0] = add_to_answer(name, cleaned[0])
    return cleaned


# --- A failed call of log_feedback or log_checkin (1.4.6) -----------------------------------------------------
# Without a Garmin login or a database these tools answered only why ("Garmin login missing or expired. ..."), so the
# model could not tell that the report was lost, and a sharp pain in the call got no doctor sentence.
LOG_TOOLS = frozenset({"log_checkin", "log_feedback"})
NOT_STORED = "Nothing was stored."
_FAILED = ("Error: ", "No data: ")
_BAD_INPUT = "Error: Invalid input"  # the model corrects the call and sends it again: only a red flag adds to it
_INTERNAL = "Error: Internal server error"  # it may have failed after the write: no claim about what is stored


# Set by plan_tools.register() and checkin_tools.register(): refused_call(arguments, detail), the tool's answer to values
# refused before it ran. It never stores a record.
REFUSED_LOG: dict = {}
REFUSED_VALUES = frozenset({"rpe", "pain", "pain_location", "sharp", "feel"})


def sharp_told(arguments):
    """Whether the arguments of a log tool tell sharp pain: true, or its text "true" (1.4.6). Nothing else counts."""
    return arguments.get("sharp") is True or arguments.get("sharp") == "true"


async def refused_log(name, arguments, argument, result):
    """`result`, launch.py's refusal of `argument` before tool `name` ran (pain 11, a place that is not listed). When the
    call tells a red flag, the tool's refused_call() answers instead, since it marks the day and says so."""
    if name not in LOG_TOOLS or not isinstance(arguments, dict):
        return result
    if not sharp_told(arguments) and not isinstance(arguments.get("symptoms"), str):
        return result  # no red flag told: the refusal stays as it is
    ask = REFUSED_LOG.get(name)
    if ask is not None and argument in REFUSED_VALUES:
        detail = tool_errors.classify_text(result.content[0].text)[1] or tool_errors.GENERIC_DETAIL
        try:
            result = _with_text(result, await asyncio.to_thread(ask, dict(arguments), detail))
        except Exception as exc:  # noqa: BLE001 - the refusal stands without the mark; the class name only
            logging.getLogger("garmin_ext.plans").warning("a refused %s call: %s", name, type(exc).__name__)
    return not_stored(name, arguments, result)


async def log_answer(name, arguments, result):
    """`result` of a tool that ran, as not_stored() gives it. A log_checkin call the SDK refused for a value's type (pain
    5.5) never reached the tool: the same as refused_log()."""
    if name == "log_checkin" and getattr(result, "is_error", False):
        text = getattr((getattr(result, "content", None) or [None])[0], "text", None)
        if isinstance(text, str) and text.startswith(_BAD_INPUT) and "nothing was stored" not in text:
            return await refused_log(name, arguments, "pain", result)
    return not_stored(name, arguments, result)


def _with_text(result, text):
    """A copy of `result` whose first block is `text`; its structured form too when it held the old text."""
    first = result.content[0]
    update: dict = {"content": [first.model_copy(update={"text": text}), *result.content[1:]]}
    structured = result.structured_content
    if isinstance(structured, dict) and structured.get("result") == first.text:
        update["structured_content"] = {**structured, "result": text}
    return result.model_copy(update=update)


def not_stored(name, arguments, result):
    """`result`, and when it is a failed call of a tool in LOG_TOOLS that had something to store: its text ends with
    NOT_STORED, and with the doctor sentence when the call reports a red flag, each unless the text says it already."""
    if name not in LOG_TOOLS or not isinstance(arguments, dict):
        return result
    if arguments.get("clear") or arguments.get("clear_all"):
        return result
    blocks = getattr(result, "content", None) or [None]
    text = getattr(blocks[0], "text", None)
    if not isinstance(text, str) or not text.startswith(_FAILED):
        return result
    flag = daily_status.red_flag_told(arguments)
    if text.startswith(_BAD_INPUT) and not flag:
        return result
    said = text
    if not text.startswith(_INTERNAL) and "nothing was stored" not in text.lower():
        said += " " + NOT_STORED
    if flag and daily_status.RED_FLAG_REFERRAL_EN not in text:
        said += " " + flag
    return result if said == text else _with_text(result, said)
