"""The morning check-in (1.3.0, CHECKIN=on): its fields, their checks, the merge of a correction, the read-back
text, the caps a record sets, and the one read the daily status calls (checkin_for).

A check-in is one record per account and local date with six fields, each null until the athlete answers it:

    feel           1-5 (5 best)
    legs           fresh | normal | heavy | sore
    symptoms       none | nose_throat | chest_fever_aches (the IOC 2022 consensus on acute respiratory illness
                   in athletes: "above the neck" and "below the neck or systemic"; groups, never diagnoses)
    pain           0-10
    pain_location  one of plan_store.PAIN_LOCATIONS (log_feedback's fixed list)
    sharp          true or false

No free text, no names, no symptom words. Null means "not asked or not answered", never "none": the caps read
only what the athlete said. Pain 0 sets pain_location to none and sharp to false. Pain above 0 needs both on the
record, and a new pain (the stored pain was 0 or null) takes them from the same call only, so a stored "not
sharp" never carries over to a new pain: a guessed false could lift a cap.

merge() is the one rule for a correction: the fields given replace the stored ones, the others stay as stored
and are never nulled (only clearing the day does that). diff() names what changed, what was kept and what is
still not answered, so the read-back after a correction drops nothing silently.

Every check raises CheckinError with a fixed text that never holds the value. Standard library only (and
plan_store, standard library at import); no database, Garmin or log call here.

checkin_for(account_hint, day) is what get_daily_status calls (rules v5): the stored record of that date, or
None. checkin_tools.register() configures it with CHECKIN=on; with the switch off it answers None and enabled()
is False, so the daily status leaves the "checkin" key out. checkins_between(account_hint, start, end) is the
same read for a span of dates, which get_weekly_status calls (1.3.2).

carried_caps() is daily rules v6, run in shadow since 1.4.2 (RULES_V6, rules_v6_mode()): a symptom or a pain that
a check-in reported keeps its cap on the days after, until a later check-in answers it again or CARRY_DAYS
pass. By default daily_status computes what v6 would recommend and logs it, and the answer stays v5's; with
RULES_V6=on (1.4.5) the answer is v6's (daily_status/v6.py).
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import re
import threading
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, cast

import plan_store as ps

FIELDS = ("feel", "legs", "symptoms", "pain", "pain_location", "sharp")
LEGS = ("fresh", "normal", "heavy", "sore")
SYMPTOMS = ("none", "nose_throat", "chest_fever_aches")
PAIN_LOCATIONS = ps.PAIN_LOCATIONS
CHECKIN_DAYS = 90  # a record goes once its day is more than 90 days before today (UTC)
PAIN_CAP = 4  # pain of 4 or more (or sharp) caps the day, as log_feedback's pain does
CAPS = ("rest", "no_hard", "shorten")

ERR_FEEL = "feel must be a whole number from 1 to 5"
ERR_LEGS = "legs must be fresh, normal, heavy or sore"
ERR_SYMPTOMS = "symptoms must be none, nose_throat or chest_fever_aches"
ERR_PAIN = "pain must be a whole number from 0 to 10"
ERR_LOCATION = "pain_location must be one of the listed locations"
ERR_SHARP = "sharp must be true or false"
ERR_NO_FIELD = "give at least one of feel, legs, symptoms or pain"
ERR_PAIN0 = "with pain 0, pain_location must be none and sharp false"
ERR_NEEDS_PAIN = "pain_location and sharp go with pain: give pain too"
ERR_PAIN_PARTS = "with pain above 0, give pain_location and sharp (ask the athlete; never guess sharp)"
ERR_DATE_FORMAT = "date must be empty (today) or YYYY-MM-DD: yesterday or today in the server's time zone"
ERR_DATE_RANGE = "date must be yesterday or today in the server's time zone; an older check-in cannot be stored"

_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)

# Daily rules v6 (in shadow by default). A check-in's cap is carried to the CARRY_DAYS days after its date. 7: the
# IOC 2022 consensus on acute respiratory illness in athletes and its companion meta-analysis (54 studies,
# 31,065 athletes) put the mean length of symptoms at 7 days; that review found no firm evidence on days to
# return, so 7 is an upper bound for an expiry, not a return-to-play rule. An expiry at all, because a carried
# "sick" that nobody clears is the failure seen in other coaches (docs/daily-status.md, Rules version 6).
# Pain gets the same 7 days: no comparable figure exists, and one plain rule is easier to check in shadow.
CARRY_DAYS = 7
CARRY_SOURCE_SYMPTOMS = "carried_symptoms"
CARRY_SOURCE_PAIN = "carried_pain"
RULES_V6_ENV = "RULES_V6"
RULES_V6_SHADOW = "shadow"
RULES_V6_OFF = "off"
RULES_V6_ON = "on"
RULES_V6_WARN_BAD = "RULES_V6 must be shadow, on or off (unset means shadow); running in shadow"
RULES_V6_INFO_ON = "daily rules version 6 is applied (RULES_V6=on)"
_LOG = logging.getLogger("garmin_ext.checkin")

Record = Dict[str, Any]


class CheckinError(ValueError):
    """A bad check-in argument or a record that is not whole; str() is a fixed text without the value."""


class CheckinUnavailable(RuntimeError):
    """checkin_for() could not read the store (the database did not answer, or the account is refused)."""


# --- checks ---------------------------------------------------------------------------------------------------


def _int_in(value: Any, low: int, high: int, error: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise CheckinError(error)
    return value


def _word_in(value: Any, allowed: Tuple[str, ...], error: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise CheckinError(error)
    return value


def check_field(name: str, value: Any) -> Any:
    """One field's value, checked (None is "not answered" and passes); CheckinError otherwise."""
    if value is None:
        return None
    if name == "feel":
        return _int_in(value, 1, 5, ERR_FEEL)
    if name == "legs":
        return _word_in(value, LEGS, ERR_LEGS)
    if name == "symptoms":
        return _word_in(value, SYMPTOMS, ERR_SYMPTOMS)
    if name == "pain":
        return _int_in(value, 0, 10, ERR_PAIN)
    if name == "pain_location":
        return _word_in(value, PAIN_LOCATIONS, ERR_LOCATION)
    if name == "sharp":
        if not isinstance(value, bool):
            raise CheckinError(ERR_SHARP)
        return value
    raise CheckinError("unknown check-in field")


def given_fields(**values: Any) -> Record:
    """The fields a call gives, checked: None and "" (a text field left empty) mean "not given" and are left
    out. Raises CheckinError for an unknown name or a bad value."""
    out: Record = {}
    for name, value in values.items():
        if name not in FIELDS:
            raise CheckinError("unknown check-in field")
        if value is None or (isinstance(value, str) and value == "" and name in ("legs", "symptoms", "pain_location")):
            continue
        out[name] = check_field(name, value)
    return out


def check_record(record: Mapping[str, Any]) -> Record:
    """A whole stored record (every field, null allowed), checked field by field and for the pain group."""
    out = {name: check_field(name, record.get(name)) for name in FIELDS}
    pain, location, sharp = out["pain"], out["pain_location"], out["sharp"]
    if pain is None and (location is not None or sharp is not None):
        raise CheckinError(ERR_NEEDS_PAIN)
    if pain == 0 and (location != "none" or sharp is not False):
        raise CheckinError(ERR_PAIN0)
    if pain is not None and pain > 0 and (location in (None, "none") or sharp is None):
        raise CheckinError(ERR_PAIN_PARTS)
    return out


def merge(old: Optional[Mapping[str, Any]], given: Mapping[str, Any]) -> Record:
    """The record a call leaves: `given` (checked fields, given_fields()) over `old` (the stored record or
    None), the fields not given kept as stored. Pain 0 sets pain_location none and sharp false (a location
    other than none, or sharp true, given with it is refused); a new pain (the stored pain was 0 or null) takes
    its location and sharp from this call only. Raises CheckinError when nothing is given or the result is not
    a whole record (check_record)."""
    if not given:
        raise CheckinError(ERR_NO_FIELD)
    base: Record = {name: (old or {}).get(name) for name in FIELDS}
    new = dict(base)
    new.update({k: check_field(k, v) for k, v in given.items() if k in FIELDS})
    if "pain" in given:
        if given["pain"] == 0:
            if given.get("pain_location") not in (None, "none") or given.get("sharp") is True:
                raise CheckinError(ERR_PAIN0)
            new["pain_location"], new["sharp"] = "none", False
        elif base["pain"] in (None, 0):
            new["pain_location"], new["sharp"] = given.get("pain_location"), given.get("sharp")
    return check_record(new)


def diff(old: Optional[Mapping[str, Any]], new: Mapping[str, Any]) -> Tuple[List[str], List[str], List[str]]:
    """(changed, kept, not_answered) in FIELDS order: the fields whose value differs from `old`, the answered
    fields that stayed as they were, and the fields still null."""
    before = old or {}
    changed = [f for f in FIELDS if new.get(f) != before.get(f)]
    kept = [f for f in FIELDS if f not in changed and new.get(f) is not None]
    not_answered = [f for f in FIELDS if new.get(f) is None]
    return changed, kept, not_answered


# --- dates and retention ----------------------------------------------------------------------------------------


def checkin_day(date: Any, today: dt.date) -> dt.date:
    """log_checkin's date: "" for today (`today`: REPORT_TZ's), else YYYY-MM-DD, yesterday or today only."""
    if date is None or (isinstance(date, str) and date.strip() == ""):
        return today
    if not isinstance(date, str) or _DATE_RE.fullmatch(date.strip()) is None:
        raise CheckinError(ERR_DATE_FORMAT)
    try:
        day = dt.date.fromisoformat(date.strip())
    except ValueError:
        raise CheckinError(ERR_DATE_FORMAT) from None
    if not today - dt.timedelta(days=1) <= day <= today:
        raise CheckinError(ERR_DATE_RANGE)
    return day


def cutoff(now: dt.datetime) -> dt.date:
    """Records of a day before this one are deleted and never read: CHECKIN_DAYS after the day, counted from
    `now` in UTC (at most one day of time-zone slack against REPORT_TZ)."""
    return (now - dt.timedelta(days=CHECKIN_DAYS)).date()


# --- what a record means ------------------------------------------------------------------------------------------


def record_caps(record: Optional[Mapping[str, Any]]) -> List[str]:
    """The caps a record sets for its date's get_daily_status, in precedence order (CAPS): "rest" for chest,
    fever or aches; "no_hard" for pain of PAIN_CAP or more, sharp pain, or nose-and-throat symptoms;
    "shorten" for feel 1 or 2 (it shortens only on a day a sensor flag fired). [] for none."""
    if not record:
        return []
    out = []
    if record.get("symptoms") == "chest_fever_aches":
        out.append("rest")
    pain = record.get("pain")
    pain_cap = isinstance(pain, int) and not isinstance(pain, bool) and pain >= PAIN_CAP
    if pain_cap or record.get("sharp") is True or record.get("symptoms") == "nose_throat":
        out.append("no_hard")
    if record.get("feel") in (1, 2):
        out.append("shorten")
    return out


def _int(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def carried_caps(day: dt.date, today_record: Optional[Mapping[str, Any]], earlier: Any) -> List[Record]:
    """Daily rules v6: the caps the check-ins of the CARRY_DAYS days before `day` carry to `day`, in CAPS order.

    today_record is the check-in of `day` (or None); earlier the records of day - CARRY_DAYS .. day - 1 in
    record_out()'s form ({"date", ...}), any order; one of another date, or not a dict, is skipped. Symptoms
    and pain are carried apart, each from the latest earlier check-in that answered it (null is "not asked",
    never "gone"):
    - symptoms: chest_fever_aches carries "rest", nose_throat "no_hard"; a later "none" ends it, and a later
      nose_throat turns a carried rest into no_hard;
    - pain: pain of PAIN_CAP or more, or sharp, carries "no_hard"; a later pain under PAIN_CAP, not sharp, ends it.
    A check-in of `day` that answers the field decides alone (v5 caps it, or it reports the cap gone): nothing
    of that field is carried. Each item: {"cap", "source" (carried_symptoms or carried_pain), "from" (the date
    of the check-in it comes from), "days" (how many days before `day`, 1 to CARRY_DAYS)}. Pure."""
    first = day - dt.timedelta(days=CARRY_DAYS)
    rows: List[Tuple[dt.date, Mapping[str, Any]]] = []
    for row in earlier if isinstance(earlier, list) else []:
        if not isinstance(row, Mapping):
            continue
        try:
            when = dt.date.fromisoformat(str(row.get("date")))
        except ValueError:
            continue
        if first <= when < day:
            rows.append((when, row))
    rows.sort(key=lambda item: item[0])
    out: List[Record] = []

    def latest(field: str) -> Optional[Tuple[dt.date, Mapping[str, Any]]]:
        if today_record is not None and today_record.get(field) is not None:
            return None
        answered = [(when, row) for when, row in rows if row.get(field) is not None]
        return answered[-1] if answered else None

    def item(cap: str, source: str, when: dt.date) -> Record:
        return {"cap": cap, "source": source, "from": when.isoformat(), "days": (day - when).days}

    found = latest("symptoms")
    if found is not None and found[1].get("symptoms") == "chest_fever_aches":
        out.append(item("rest", CARRY_SOURCE_SYMPTOMS, found[0]))
    pain = latest("pain")
    if pain is not None:
        level = _int(pain[1].get("pain"))
        if (level is not None and level >= PAIN_CAP) or pain[1].get("sharp") is True:
            out.append(item("no_hard", CARRY_SOURCE_PAIN, pain[0]))
    if found is not None and found[1].get("symptoms") == "nose_throat":
        out.append(item("no_hard", CARRY_SOURCE_SYMPTOMS, found[0]))
    return out


_WARNED: Dict[str, bool] = {}


def rules_v6_mode(environ: Optional[Mapping[str, str]] = None) -> str:
    """RULES_V6 as this version runs it: "shadow" (unset, the default), "off" or "on" (1.4.5: the daily
    status applies rules v6, with one INFO line per process that says so). Any other value runs as shadow, with one
    warning line per process."""
    env = os.environ if environ is None else environ
    value = (env.get(RULES_V6_ENV) or "").strip().lower()
    if value in ("", RULES_V6_SHADOW):
        return RULES_V6_SHADOW
    if value == RULES_V6_OFF:
        return value
    if value == RULES_V6_ON:
        with _LOCK:
            said = _WARNED.get("on")
            _WARNED["on"] = True
        if not said:  # an install that had RULES_V6=on set before 1.4.5 sees the change in its log
            _LOG.info(RULES_V6_INFO_ON)
        return value
    with _LOCK:
        warn = not _WARNED.get("bad")
        _WARNED["bad"] = True
    if warn:
        _LOG.warning(RULES_V6_WARN_BAD)
    return RULES_V6_SHADOW


_SYMPTOM_TEXT = {
    "none": "no cold symptoms",
    "nose_throat": "nose and throat only",
    "chest_fever_aches": "chest, fever or aches",
}


def read_back_en(day: dt.date, record: Mapping[str, Any]) -> str:
    """One English line for the athlete: "Stored for 2026-12-07: feel 2 of 5, legs heavy, nose and throat only,
    no pain." Fields not answered are named at the end."""
    parts = []
    if record.get("feel") is not None:
        parts.append(f"feel {record['feel']} of 5")
    if record.get("legs") is not None:
        parts.append(f"legs {record['legs']}")
    if record.get("symptoms") is not None:
        parts.append(_SYMPTOM_TEXT.get(str(record["symptoms"]), "symptoms not clear"))
    pain = record.get("pain")
    if pain == 0:
        parts.append("no pain")
    elif pain is not None:
        where = str(record.get("pain_location") or "").replace("_", " ")
        sharp = "sharp" if record.get("sharp") else "not sharp"
        parts.append(f"pain {pain} of 10 at the {where}, {sharp}")
    missing = [f for f in ("feel", "legs", "symptoms", "pain") if record.get(f) is None]
    text = f"Stored for {day.isoformat()}: " + (", ".join(parts) if parts else "nothing answered")
    if missing:
        text += "; not answered: " + ", ".join(missing)
    return text + "."


def record_out(day: dt.date, record: Mapping[str, Any]) -> Record:
    """The answer form of a stored record: its date and the six fields (null: not answered)."""
    out: Record = {"date": day.isoformat()}
    out.update({name: record.get(name) for name in FIELDS})
    return out


# --- the read the daily status calls ------------------------------------------------------------------------------

Reader = Callable[[Optional[str], dt.date], Optional[Record]]
# None: the span cannot be counted in full (it starts before the retention cutoff)
SpanReader = Callable[[Optional[str], dt.date, dt.date], Optional[List[Record]]]
_LOCK = threading.Lock()
_STATE: Dict[str, Any] = {}


def configure(
    reader: Optional[Reader],
    span_reader: Optional[SpanReader] = None,
    red_flag_reader: Optional[Callable[[Optional[str], dt.date], Tuple[str, ...]]] = None,
) -> None:
    """Turn the check-in read on (reader(account_hint, day) -> record or None; span_reader(account_hint, start,
    end) -> the records of those dates; red_flag_reader(account_hint, day) -> red_flag_held's answer) or off (None,
    which turns all off). checkin_tools.register() calls it with CHECKIN=on."""
    with _LOCK:
        _STATE.pop("span", None)
        _STATE.pop("red_flag", None)
        if reader is None:
            _STATE.pop("reader", None)
            return
        _STATE["reader"] = reader
        if span_reader is not None:
            _STATE["span"] = span_reader
        if red_flag_reader is not None:
            _STATE["red_flag"] = red_flag_reader


def enabled() -> bool:
    """True when CHECKIN=on and the check-in tools are registered with their store (configure() was called).
    Cheap: no database call."""
    with _LOCK:
        return "reader" in _STATE


def checkin_for(account_hint: Optional[str], day: dt.date) -> Optional[Record]:
    """The stored check-in of local date `day`, as record_out() gives it ({"date", "feel", "legs", "symptoms",
    "pain", "pain_location", "sharp"}, null for a field not answered), or None: no record for that date, no
    Garmin account found, or CHECKIN off (enabled() False). `account_hint` is the Garmin profile id of the
    caller's own Garmin answers (daily_status.profile_id(payloads); often None in key mode). It is only a hint,
    never the account: the account is the one checkin_tools binds itself (the signed-in profile's, read with one
    guarded Garmin call and kept 6 hours, which must match the account the history index recorded). With a
    recorded account, a hint is compared with it instead of that call; without one, a hint that differs only
    makes it look the account up again. Raises CheckinUnavailable when the database or that Garmin call does not
    answer, or the stored data or the hint belongs to another Garmin account: the caller then shows no
    check-in. Blocking (a database call, at most one Garmin call): run it in a worker thread with a timeout."""
    with _LOCK:
        reader: Optional[Reader] = _STATE.get("reader")
    if reader is None:
        return None
    return reader(account_hint, day)


def checkins_between(account_hint: Optional[str], start: dt.date, end: dt.date) -> Optional[List[Record]]:
    """The stored check-ins of the local dates start..end, oldest first, each as record_out() gives it, or None
    when the check-in is off (enabled() False), no span read is configured or start is past the 90 days (1.4.1:
    the count would be short). [] when none is stored or no
    Garmin account is found. The account and the failures are checkin_for's: CheckinUnavailable when the
    database or the account lookup does not answer, or the data belongs to another account. Blocking: run it in
    a worker thread with a timeout. get_weekly_status calls it (1.3.2)."""
    with _LOCK:
        on, span = "reader" in _STATE, _STATE.get("span")
    if not on or span is None:
        return None
    return cast(Optional[List[Record]], span(account_hint, start, end))


def red_flag_held(account_hint: Optional[str], day: dt.date) -> Tuple[str, ...]:
    """1.4.5: the kinds of red flag logged on `day` (red_flag_days.py), by either log tool; () with the
    check-in off. The account and the failures are checkin_for's."""
    with _LOCK:
        read = _STATE.get("red_flag") if "reader" in _STATE else None
    return tuple(read(account_hint, day)) if read is not None else ()
