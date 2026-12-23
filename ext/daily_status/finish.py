"""The morning check-in reader (CHECKIN=on), daily rules v6 in shadow, and the cap stage that finishes a status
(finish_status)."""

from __future__ import annotations

import datetime as dt
import asyncio
import importlib
import threading
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Optional, Tuple, cast
from zoneinfo import ZoneInfo

import status_common as sc

from daily_status.consts import (
    MISSING_MARKS,
    PLAN_TIMEOUT_S,
    RECOMMENDATION_EN,
    RED_FLAG_DAY_EN,
    UNCHECKED_NOTE_EN,
    log,
)
from daily_status.notes import (
    put_notes,
    race_note,
    red_flag_kinds,
    referral_said,
    symptom_note,
)
from daily_status.rules import (
    apply_caps,
    apply_red_flag,
    checkin_out,
)
from daily_status.plan import (
    PlanFacts,
    add_plan,
    plan_call,
    profile_id,
)
from daily_status.v6 import (
    CARRIED_PAIN,
    MISSING_EARLIER,
    apply_v6,
    carry,
)


# --- the morning check-in (CHECKIN=on) and the cap stage -------------------------------------------------------
#
# Rules v5 (1.3.0). ext/checkin.py (the check-in lane) stores the athlete's morning check-in. The adapter below is
# the only place that knows it: checkin_reader() imports it lazily and gives its reader while the switch is on;
# a missing module, the switch off or any failure there is "no check-in" (no "checkin" key, no check-in caps).
# The reader runs in a daemon thread under PLAN_TIMEOUT_S, beside the plan lookup; a failure or a timeout is one
# fixed log line and the report without the check-in.

# (account hint, report date) -> the stored record of that date or None. The hint is the Garmin profile id of
# the day's answers (None when they carry none, as in key mode): checkin.py binds the account itself.
CheckinReader = Callable[[Optional[str], dt.date], Any]


def checkin_reader() -> Optional[CheckinReader]:
    """checkin.checkin_for while the check-in switch is on (checkin.enabled()), else None. No database access."""
    try:
        module = importlib.import_module("checkin")
    except ImportError:
        return None
    try:
        reader = cast(CheckinReader, module.checkin_for)
        on = bool(module.enabled())
    except Exception as exc:  # noqa: BLE001 - no check-in, never a failed report
        sc.log_soft_failure(log, "checkin: the check-in reader is not available", exc)
        return None
    return reader if on else None


def checkin_expected() -> Tuple[type, ...]:
    """(checkin.CheckinUnavailable,): the reader's own failure (its store did not answer, or the account is
    refused), logged as a warning, not as a bug. () when the module or the class is missing."""
    try:
        found = getattr(importlib.import_module("checkin"), "CheckinUnavailable", None)
    except ImportError:
        return ()
    return (found,) if isinstance(found, type) and issubclass(found, Exception) else ()


def _read_checkin(reader: CheckinReader, account: Optional[str], day: dt.date) -> Tuple[Optional[Dict[str, Any]]]:
    """The reader's record for day as checkin_out() keeps it, in a 1-tuple (plan_call's None means it failed). A
    record that names another date is no record: a check-in caps its own date only."""
    value = reader(account, day)
    when = value.get("date", value.get("day")) if isinstance(value, Mapping) else None
    if when is not None and str(when) != day.isoformat():
        return (None,)
    return (checkin_out(value),)


async def checkin_lookup(day: dt.date, payloads: Mapping[str, Any]) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """(whether the answer shows "checkin", the record or None). (False, None) with the switch off, on a failure
    and on a timeout."""
    reader = checkin_reader()
    if reader is None:
        return False, None
    account = profile_id(payloads)
    found = await plan_call(
        lambda: _read_checkin(reader, account, day), PLAN_TIMEOUT_S, what="checkin", expected=checkin_expected()
    )
    return (False, None) if found is None else (True, found[0])


async def _no_plan() -> Optional[PlanFacts]:
    return None


# --- daily rules v6, in shadow (1.4.2) ---------------------------------------------------------------------------
#
# v6 carries a check-in's cap to the days after it (checkin.carried_caps). By default it runs in shadow only
# (RULES_V6, checkin.rules_v6_mode; RULES_V6=on applies it, v6.py): the check-ins of the 7 days before the report's date are read after the v5
# read (so the account is cached and no second Garmin call is made; at most SHADOW_TIMEOUT_S), and once the v5
# cap stage has made the answer, the code v6 would give is worked out and, when a cap is carried, one INFO line
# per report date per process says whether v6 would differ (log_shadow; the two codes and the cap kinds go at
# DEBUG only). The shadow never changes the answer: no key, no level, no flag, no recommendation, and
# rules_version stays RULES_VERSION. Not in the answer at all, so Claude cannot pass a shadow verdict on as
# advice (the owner keeps v5 advice until after the A race; a recent_symptoms field waits for 1.5.0).
SHADOW_TIMEOUT_S = 1.0
# INFO: the report's date, same or differs, and how many days back the oldest carried check-in is. No code and no
# kind: a code with a kind (or the kind alone) tells the symptom class (review R1 F4).
SHADOW_LOG = "rules v6 shadow: report %s: %s; carried from %s"
# DEBUG only: the two recommendation codes and where each carried cap comes from.
SHADOW_LOG_DEBUG = "rules v6 shadow detail: report %s: v5 %s, v6 %s; carried %s"
# The report dates this process has logged the INFO line for (one line per date, so the lines count days, not
# calls); the oldest are dropped past SHADOW_DATES_MAX.
SHADOW_DATES_MAX = 400
_SHADOW_LOGGED: Dict[str, None] = {}
_SHADOW_LOCK = threading.Lock()


class Earlier(NamedTuple):
    """What the second check-in read gives: the check-ins of the CARRY_DAYS days before the report's date (None:
    the store cannot give the span whole) and the kinds of red flag logged today (today's report only; None: the
    marks could not be read)."""

    records: Optional[List[Any]]
    red_flag: Optional[Tuple[str, ...]]


def _read_earlier(day: dt.date, account: Optional[str], is_today: bool) -> Earlier:
    """checkin.checkins_between for the days before `day`, and checkin.red_flag_held. One that fails does not take
    the other's answer away."""
    module = importlib.import_module("checkin")
    start = day - dt.timedelta(days=int(module.CARRY_DAYS))
    try:
        records = module.checkins_between(account, start, day - dt.timedelta(days=1))
    except Exception as exc:  # noqa: BLE001 - no earlier check-ins, never a failed report
        sc.log_soft_failure(log, "checkin: the earlier check-ins lookup failed", exc, checkin_expected())
        records = None
    read = getattr(module, "red_flag_held", None) if is_today else None
    held: Optional[Tuple[str, ...]] = ()
    if read is not None:
        try:
            held = tuple(read(account, day))
        except Exception as exc:  # noqa: BLE001 - "not known", never a failed report
            sc.log_soft_failure(log, "checkin: the red-flag marks could not be read", exc, checkin_expected())
            held = None
    return Earlier(records if isinstance(records, list) else None, held)


async def earlier_checkins(
    day: dt.date, payloads: Mapping[str, Any], is_today: bool, timeout_s: float
) -> Optional[Earlier]:
    """The second check-in read, for the notes (1.4.5) and rules v6, or None: a failure or a timeout."""
    try:
        module = importlib.import_module("checkin")
        if not hasattr(module, "checkins_between") or not module.enabled():
            return Earlier(None, ())  # nothing to read
    except Exception as exc:  # noqa: BLE001 - no note, never a failed report
        sc.log_soft_failure(log, "checkin: the earlier check-ins are not available", exc)
        return None
    account = profile_id(payloads)
    return await plan_call(
        lambda: _read_earlier(day, account, is_today), timeout_s, what="earlier", expected=checkin_expected()
    )


def v6_mode() -> str:
    """RULES_V6 (checkin.rules_v6_mode): "off", "shadow" or "on"; "off" when the check-in module cannot say."""
    try:
        read = getattr(importlib.import_module("checkin"), "rules_v6_mode", None)
        return str(read()) if read is not None else "off"
    except Exception as exc:  # noqa: BLE001 - rules v5, never a failed report
        sc.log_soft_failure(log, "rules v6: not available", exc)
        return "off"


def shadow_v6(
    status: Mapping[str, Any],
    record: Optional[Mapping[str, Any]],
    earlier: Any,
    planned: Optional[List[Dict[str, Any]]] = None,
    plan_hard_left: bool = False,
    pain: Optional[Mapping[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Daily rules v6 on a finished v5 status, without touching it: {"date", "v5", "v6", "carried"} when a cap is
    carried (checkin.carried_caps), else None. Each carried cap acts on the code the one before left, as in
    caps_for: rest makes the code rest, no_hard is the pain table (pain_capped) on the same planned workouts
    and hard session the v5 caps read. So v6 is never weaker than v5."""
    try:
        module = importlib.import_module("checkin")
        day = dt.date.fromisoformat(str(status.get("date")))
    except (ImportError, ValueError):
        return None
    carried = module.carried_caps(day, record, earlier)
    if not carried:
        return None
    v5 = str(status.get("recommendation"))
    today = planned if planned is not None else status.get("today")
    hard_left = plan_hard_left or bool(pain and pain.get("hard_left"))
    code, _ = carry(v5, str(status.get("level")), today, hard_left, carried)
    return {"date": day.isoformat(), "v5": v5, "v6": code, "carried": carried}


def _first_shadow_of(when: str) -> bool:
    """True the first time this process logs the shadow for report date `when`."""
    with _SHADOW_LOCK:
        if when in _SHADOW_LOGGED:
            return False
        _SHADOW_LOGGED[when] = None
        while len(_SHADOW_LOGGED) > SHADOW_DATES_MAX:
            del _SHADOW_LOGGED[next(iter(_SHADOW_LOGGED))]
        return True


def log_shadow(shadow: Mapping[str, Any]) -> None:
    """The shadow's log lines. INFO, once per report date per process: the date, same or differs, and how many
    days back the oldest carried check-in is ("2d"). DEBUG, on every full report: the v5 and v6 codes and where
    each carried cap comes from ("symptoms 2d", "pain 1d"). Fixed words, a date and small numbers only: never a
    symptom, a pain value, a location or a Garmin value; a code that is not one of RECOMMENDATION_EN's reads
    "other"."""

    def code(value: Any) -> str:
        return value if isinstance(value, str) and value in RECOMMENDATION_EN else "other"

    def age(value: Any) -> Optional[int]:
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    v5, v6 = code(shadow.get("v5")), code(shadow.get("v6"))
    parts, ages = [], []
    for item in shadow.get("carried") or []:
        kind = "symptoms" if item.get("source") == "carried_symptoms" else "pain"
        days = age(item.get("days"))
        parts.append(f"{kind} {'?' if days is None else days}d")
        if days is not None:
            ages.append(days)
    when = dt.date.fromisoformat(str(shadow.get("date"))).isoformat()
    log.debug(SHADOW_LOG_DEBUG, when, v5, v6, ", ".join(parts) or "none")
    if _first_shadow_of(when):
        oldest = f"{max(ages)}d" if ages else "?d"
        log.info(SHADOW_LOG, when, "same" if v5 == v6 else "differs", oldest)


async def finish_status(
    status: Dict[str, Any],
    day: dt.date,
    zone: ZoneInfo,
    payloads: Dict[str, Any],
    entries: Optional[List[Dict[str, Any]]],
    today_entries: Optional[List[Dict[str, Any]]],
    now: dt.datetime,
    key_mode: bool,
) -> None:
    """The last steps of a full status (rules v5): the plan section (full mode only, add_plan) and the check-in
    (both modes, checkin_lookup) side by side, then the one cap stage (apply_caps), a red flag logged today over
    all of it (apply_red_flag, 1.4.6), and the notes beside the rules (put_notes)."""
    is_today = day == sc.local_now(zone, now).date()
    plan = _no_plan() if key_mode else add_plan(status, day, zone, payloads, entries, today_entries, now)
    mode = v6_mode()
    # today's red flag and rules v6 need this read, so it waits as long as the first one; the shadow alone does not
    wait = PLAN_TIMEOUT_S if is_today or mode == "on" else SHADOW_TIMEOUT_S
    facts, (shown, record, earlier) = await asyncio.gather(plan, _checkin_and_earlier(day, payloads, is_today, wait))
    if shown:
        status["checkin"] = record
    # what each switched-on store's read says of today's red flags; None: it did not answer
    flags_read = [read.red_flag for read in (facts, earlier) if read is not None]
    if facts is None:
        facts = PlanFacts(None, None, False, None)
    apply_caps(status, facts.pain, record, facts.planned, facts.hard_left, facts.swap_key)
    context = status.get("plan_context")
    if isinstance(context, dict) and "pain_cap" in status:  # the check-in's pain counts too
        context["pain_cap"] = True
    records = earlier.records if earlier is not None else None
    if mode == "on":
        _rules_v6(status, day, record, records, facts)
    notes: Dict[str, Any] = {"race_note": race_note(facts.races)}
    if is_today:  # these two speak of today
        held = red_flag_kinds(record, tuple(kind for found in flags_read for kind in found or ()))
        if held:
            apply_red_flag(status)
            notes["race_note"] = None  # it speaks of a level and a recommendation for racing: not beside the doctor
            notes["red_flag_note"] = RED_FLAG_DAY_EN[held]
        unread = bool(flags_read) and all(found is None for found in flags_read)  # one table: one answer is enough
        if unread and not held and not referral_said(status):
            notes["unchecked_note"] = UNCHECKED_NOTE_EN
            status["missing"] = list(status.get("missing") or []) + [MISSING_MARKS]
        notes["symptom_note"] = symptom_note(day, record, records, held, facts.sharp_days, carried=mode == "on")
    put_notes(status, notes)
    if records is not None and mode == "shadow":  # rules v6 in shadow: one log line, never the answer
        try:
            shadow = shadow_v6(status, record, records, facts.planned, facts.hard_left, facts.pain)
            if shadow is not None:
                log_shadow(shadow)
        except Exception as exc:  # noqa: BLE001 - the answer is made; the shadow never fails it
            sc.log_soft_failure(log, "rules v6 shadow: failed", exc)


def _rules_v6(
    status: Dict[str, Any],
    day: dt.date,
    record: Optional[Mapping[str, Any]],
    records: Optional[List[Any]],
    facts: PlanFacts,
) -> None:
    """Rules v6 (RULES_V6=on) on the status v5 finished. With the check-in on and no answer from the second read, no
    cap can be carried: "missing" says so."""
    if records is None and checkin_reader() is not None:
        status["missing"] = list(status.get("missing") or []) + [MISSING_EARLIER]
    carried = importlib.import_module("checkin").carried_caps(day, record, records)
    hard_left = facts.hard_left or bool(facts.pain and facts.pain.get("hard_left"))
    apply_v6(status, carried, facts.planned, hard_left, facts.swap_key, facts.races)
    context = status.get("plan_context")
    if isinstance(context, dict) and any(item["source"] == CARRIED_PAIN for item in carried):
        context["pain_cap"] = True


async def _checkin_and_earlier(
    day: dt.date, payloads: Mapping[str, Any], is_today: bool, timeout_s: float
) -> Tuple[bool, Optional[Dict[str, Any]], Optional[Earlier]]:
    """checkin_lookup, then (only when it answered) the earlier check-ins the notes and rules v6 read: None with the
    check-in off, Earlier(None, None) when a read did not answer."""
    shown, record = await checkin_lookup(day, payloads)
    earlier = None
    if not shown and checkin_reader() is None:
        return shown, record, None
    if shown:
        try:
            earlier = await earlier_checkins(day, payloads, is_today, timeout_s)
        except Exception as exc:  # noqa: BLE001 - a thread that cannot start, say: no note, never a failed report
            sc.log_soft_failure(log, "checkin: the earlier check-ins lookup failed", exc)
    return shown, record, earlier or Earlier(None, None)
