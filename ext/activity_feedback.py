"""How one Garmin activity felt (1.4.0, ACTIVITY_FEEDBACK=on): the checks, the merge, sRPE, the read-back and
the read helpers other modules call.

log_feedback's activity form (plan_tools.PlanService.feedback_activity) stores, per account and Garmin activity
(history.activity_feedback, migration 007, plan_store's save_activity_feedback), the effort (rpe 1-10, the scale
log_feedback always had), for a swim the equipment used (EQUIPMENT, a fixed list) and lengths the athlete says
were of another kind (LENGTH_CLASSES, a fixed list), and beside them what Garmin's activity summary said when it
was logged: the sport group, an intensity band from Garmin's training-effect label (BANDS) and the moving time.
equipment is None until a call gives it (nothing declared: the store's NULL) and [] when the athlete said no
equipment was used; a later call that leaves equipment out keeps the stored value. No free text, no names, no
pain (pain stays with log_feedback's date and plan forms, the ones get_daily_status reads), so nothing here
changes the daily advice.

sRPE (Foster's session RPE) = rpe x moving minutes, computed on read from the stored moving time, never from an
estimate: without Garmin's moving time it is null and listed in "missing".

Read helpers (the switch off: None and [], nothing read):

    activity_feedback(account_fp, activity_id)          -> one record (record()) or None
    account_for_activity(raw)                           -> the account an activity's record is under, or None
    enabled()                                           -> whether the helpers read anything
    rpe_history(account_fp, sport, band, ...)           -> the athlete's earlier records of that sport and band
    account_for_profile(profile_id)                     -> the account fingerprint to pass, or None

plan_tools.register() configures the store with the switch on (configure()); tests pass `store=`. Standard
library only (status_common for the Garmin number and sport helpers).
"""

from __future__ import annotations

import datetime as dt
import re
import threading
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import status_common as sc

EQUIPMENT = ("fins", "pull_buoy", "paddles", "snorkel", "kickboard")
LENGTH_CLASSES = ("normal", "fins", "drill", "rest", "kick")
SPORTS = ("run", "bike", "swim", "other")
BANDS = ("easy", "moderate", "hard")
# Garmin's training-effect label (summaryDTO.trainingEffectLabel) -> band. Any other label (NO_BENEFIT, a new one):
# no band, listed in "missing".
LABEL_BANDS = {
    "RECOVERY": "easy",
    "AEROBIC_BASE": "easy",
    "TEMPO": "moderate",
    "LACTATE_THRESHOLD": "hard",
    "VO2MAX": "hard",
    "ANAEROBIC_CAPACITY": "hard",
    "SPEED": "hard",
    "SPRINT": "hard",
}
LENGTH_MAX = 2000  # a length's number, 1 = the activity's first length (rest lengths count)
OVERRIDES_MAX = 300
ACTIVITY_ID_MAX = 2**63 - 1
LOG_DAYS = 7  # an activity of the last 7 local days (today included) may be logged
HISTORY_DAYS = 180
HISTORY_LIMIT = 50
MOVING_MAX_S = 7 * 24 * 3600

ERR_ACTIVITY_ID = (
    "activity_id must be a Garmin activity id (digits only), from get_activities or get_activities_by_date"
)
ERR_EQUIPMENT = "equipment must be a list of: " + ", ".join(EQUIPMENT)
ERR_LENGTHS = (
    f'lengths_override must be a list of at most {OVERRIDES_MAX} items, each {{"length": n, "class": c}} with n a '
    f"whole number from 1 to {LENGTH_MAX} (each length once) and c one of: " + ", ".join(LENGTH_CLASSES)
)
ERR_NOTHING = "give rpe, equipment or lengths_override"
ERR_FIRST = "the first feedback for an activity needs rpe"
ERR_RPE = "rpe must be a whole number from 1 to 10"

KEYS = (
    "activity_id",
    "day",
    "sport",
    "band",
    "moving_s",
    "rpe",
    "equipment",
    "lengths_override",
    "created_at",
    "updated_at",
)


class ActivityFeedbackError(ValueError):
    """A bad value or a call that does not make a whole record (a fixed text, never a value)."""


# --- checks --------------------------------------------------------------------------------------------------


def check_activity_id(value: Any) -> int:
    """A positive Garmin activity id below 2**63 (an int, or a string of ASCII digits)."""
    number = sc.path_int_id(value)
    if number is None or number > ACTIVITY_ID_MAX:
        raise ActivityFeedbackError(ERR_ACTIVITY_ID)
    return number


def check_rpe(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10:
        raise ActivityFeedbackError(ERR_RPE)
    return value


def check_equipment(value: Any) -> List[str]:
    """The equipment list, each item once, in EQUIPMENT's order; [] for none."""
    if not isinstance(value, (list, tuple)) or len(value) > len(EQUIPMENT) * 2:
        raise ActivityFeedbackError(ERR_EQUIPMENT)
    items = set()
    for item in value:
        if not isinstance(item, str) or item.strip().lower() not in EQUIPMENT:
            raise ActivityFeedbackError(ERR_EQUIPMENT)
        items.add(item.strip().lower())
    return [e for e in EQUIPMENT if e in items]


def check_lengths(value: Any) -> List[Dict[str, Any]]:
    """The lengths_override list, by length number; [] for none. Each item {"length": n, "class": c}, nothing
    else, and each length once."""
    if not isinstance(value, (list, tuple)) or len(value) > OVERRIDES_MAX:
        raise ActivityFeedbackError(ERR_LENGTHS)
    out: Dict[int, str] = {}
    for item in value:
        if not isinstance(item, Mapping) or set(item) != {"length", "class"}:
            raise ActivityFeedbackError(ERR_LENGTHS)
        n, cls = item["length"], item["class"]
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= LENGTH_MAX or n in out:
            raise ActivityFeedbackError(ERR_LENGTHS)
        if not isinstance(cls, str) or cls.strip().lower() not in LENGTH_CLASSES:
            raise ActivityFeedbackError(ERR_LENGTHS)
        out[n] = cls.strip().lower()
    return [{"length": n, "class": out[n]} for n in sorted(out)]


def given_values(rpe: Any, equipment: Any, lengths_override: Any) -> Dict[str, Any]:
    """The values a call gives (None: not given), each checked; ActivityFeedbackError when none is given."""
    out: Dict[str, Any] = {}
    if rpe is not None:
        out["rpe"] = check_rpe(rpe)
    if equipment is not None:
        out["equipment"] = check_equipment(equipment)
    if lengths_override is not None:
        out["lengths_override"] = check_lengths(lengths_override)
    if not out:
        raise ActivityFeedbackError(ERR_NOTHING)
    return out


def check_facts(facts: Mapping[str, Any]) -> Dict[str, Any]:
    """What Garmin's summary said (summary_facts' form), checked again before a write: day a date or None, sport
    one of SPORTS, band one of BANDS or None, moving_s a whole number of seconds or None."""
    day = facts.get("day")
    if day is not None and (not isinstance(day, dt.date) or isinstance(day, dt.datetime)):
        raise ActivityFeedbackError("activity feedback: day must be a date")
    sport = facts.get("sport") or "other"
    if sport not in SPORTS:
        raise ActivityFeedbackError("activity feedback: unknown sport")
    band = facts.get("band")
    if band is not None and band not in BANDS:
        raise ActivityFeedbackError("activity feedback: unknown band")
    moving = facts.get("moving_s")
    if moving is not None and (
        isinstance(moving, bool) or not isinstance(moving, int) or not 0 < moving <= MOVING_MAX_S
    ):
        raise ActivityFeedbackError("activity feedback: moving_s must be whole seconds")
    return {"day": day, "sport": sport, "band": band, "moving_s": moving}


def merge(old: Optional[Mapping[str, Any]], given: Mapping[str, Any]) -> Dict[str, Any]:
    """The values a call leaves: those given over the stored ones (old). A first record needs rpe. equipment
    stays None (never given: nothing declared) until a call gives a list; [] is "no equipment used"."""
    if not given:
        raise ActivityFeedbackError(ERR_NOTHING)
    if old is None and "rpe" not in given:
        raise ActivityFeedbackError(ERR_FIRST)
    was = old or {}
    equipment = given.get("equipment", was.get("equipment"))
    return {
        "rpe": check_rpe(given.get("rpe", was.get("rpe"))),
        "equipment": None if equipment is None else check_equipment(equipment),
        "lengths_override": check_lengths(given.get("lengths_override", was.get("lengths_override") or [])),
    }


# --- Garmin's activity summary ---------------------------------------------------------------------------------

_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)


def summary_facts(raw: Any) -> Dict[str, Any]:
    """Sport group, local day, intensity band and moving seconds from get_activity's answer (summaryDTO, or the
    activity list's flat form); a value Garmin did not give is None. No name or note is read."""
    a: Dict[str, Any] = raw if isinstance(raw, dict) else {}
    inner = a.get("summaryDTO")
    s: Dict[str, Any] = inner if isinstance(inner, dict) else a
    key = sc.dig(a, "activityTypeDTO", "typeKey") or sc.dig(a, "activityType", "typeKey")
    sport = sc.sport_group(key) if isinstance(key, str) else "other"
    text = str(s.get("startTimeLocal") or a.get("startTimeLocal") or "")[:10]
    day: Optional[dt.date] = None
    if _DATE_RE.fullmatch(text):
        try:
            day = dt.date.fromisoformat(text)
        except ValueError:
            day = None
    label = s.get("trainingEffectLabel") or a.get("trainingEffectLabel")
    band = LABEL_BANDS.get(label.strip().upper()) if isinstance(label, str) else None
    moving = sc.num(s.get("movingDuration"))
    moving_s = int(round(moving)) if moving is not None and 0 < moving <= MOVING_MAX_S else None
    moving_s = moving_s or None  # under half a second rounds to 0: no moving time, never a refused call
    return {"day": day, "sport": sport, "band": band, "moving_s": moving_s}


def owner_profile(raw: Any) -> Optional[str]:
    """The profile id Garmin names as the activity's owner (userProfileId, else ownerId), or None."""
    a = raw if isinstance(raw, dict) else {}
    for name in ("userProfileId", "ownerId"):
        value = a.get(name)
        if isinstance(value, (int, str)) and not isinstance(value, bool) and str(value).strip():
            return str(value).strip()
    return None


# --- the answer ------------------------------------------------------------------------------------------------


def srpe(rpe: Any, moving_s: Any) -> Optional[int]:
    """Foster's session RPE: rpe x moving minutes, whole; None without both."""
    if isinstance(rpe, bool) or not isinstance(rpe, int) or isinstance(moving_s, bool):
        return None
    if not isinstance(moving_s, int) or moving_s <= 0:
        return None
    return int(round(rpe * moving_s / 60.0))


def missing(row: Mapping[str, Any]) -> List[Dict[str, str]]:
    """What a record lacks, each {"field", "reason"}: never estimated."""
    out: List[Dict[str, str]] = []
    if row.get("moving_s") is None:
        out.append({"field": "srpe", "reason": "Garmin gave no moving time for this activity"})
    if row.get("band") is None:
        out.append({"field": "intensity_band", "reason": "Garmin gave no training-effect label for this activity"})
    return out


def equipment_of(row: Mapping[str, Any]) -> Optional[List[str]]:
    """A row's equipment: None when never given (nothing declared), [] for "no equipment used", else the list."""
    value = row.get("equipment")
    return None if value is None else list(value)


def record(row: Mapping[str, Any]) -> Dict[str, Any]:
    """A stored row as the read helpers and the answer give it."""
    day = row.get("day")
    moving = row.get("moving_s")
    stamp = row.get("updated_at")
    return {
        "activity_id": row.get("activity_id"),
        "date": day.isoformat() if isinstance(day, dt.date) else None,
        "sport": row.get("sport"),
        "intensity_band": row.get("band"),
        "rpe": row.get("rpe"),
        "equipment": equipment_of(row),
        "lengths_override": [dict(x) for x in row.get("lengths_override") or []],
        "moving_min": round(moving / 60.0, 1) if isinstance(moving, int) and moving > 0 else None,
        "srpe": srpe(row.get("rpe"), moving),
        "logged_at": stamp.isoformat() if isinstance(stamp, dt.datetime) else None,
        "missing": missing(row),
    }


def read_back_en(row: Mapping[str, Any]) -> str:
    """One line to say back: the activity, its effort and, for a swim, the equipment ("equipment not given" when
    no call gave it, "equipment: none (...)" for []) and the lengths."""
    day = row.get("day")
    head = f"Activity {row.get('activity_id')} ({row.get('sport') or 'other'}"
    head += f", {day.isoformat()})" if isinstance(day, dt.date) else ")"
    parts = [f"effort {row.get('rpe')} of 10"]
    equipment = equipment_of(row)
    lengths = row.get("lengths_override") or []
    if equipment:
        parts.append("equipment: " + ", ".join(equipment))
    elif equipment is not None:
        parts.append("equipment: none (no " + ", ".join(EQUIPMENT[:-1]) + " or " + EQUIPMENT[-1] + ")")
    elif row.get("sport") == "swim":
        parts.append("equipment not given")
    if lengths:
        parts.append("lengths " + ", ".join(f"{x['length']} {x['class']}" for x in lengths))
    return head + ": " + "; ".join(parts) + "."


# --- read helpers ----------------------------------------------------------------------------------------------

_STORE: Dict[str, Optional[Callable[[], Any]]] = {"fn": None}
_LOCK = threading.Lock()


def configure(store_fn: Optional[Callable[[], Any]]) -> None:
    """The plan store the read helpers use (plan_tools.register with the switch on); None turns them off."""
    with _LOCK:
        _STORE["fn"] = store_fn


def _store(store: Any) -> Any:
    if store is not None:
        return store
    with _LOCK:
        fn = _STORE["fn"]
    return fn() if fn is not None else None


def enabled() -> bool:
    """True when the read helpers have a store (ACTIVITY_FEEDBACK=on); False reads nothing."""
    with _LOCK:
        return _STORE["fn"] is not None


def account_for_activity(raw: Any, *, store: Any = None) -> Optional[str]:
    """The account fingerprint log_feedback stores an activity's record under (the account the history index
    recorded), or None: the switch off, no account yet, or Garmin names no owner or another owner for the
    activity (owner_profile), as log_feedback refuses both. May raise the store's StoreError."""
    st = _store(store)
    if st is None:
        return None
    owner = owner_profile(raw)
    if owner is None:  # fail closed: nothing shows the activity is this account's
        return None
    fp = st.history_account()
    if fp is None or st.account_fp(owner) != fp:
        return None
    return str(fp)


def account_for_profile(profile_id: Any, *, store: Any = None) -> Optional[str]:
    """The account fingerprint of a Garmin profile id, only when it is the account the history index recorded
    (the one log_feedback stores under); None otherwise or with the switch off. May raise the store's
    StoreError."""
    st = _store(store)
    if st is None or profile_id is None:
        return None
    recorded = st.history_account()
    fp = st.account_fp(profile_id)
    return str(fp) if recorded is not None and fp == recorded else None


def activity_feedback(account_fp: str, activity_id: Any, *, store: Any = None) -> Optional[Dict[str, Any]]:
    """The athlete's feedback for one activity (record(): rpe, equipment, lengths_override, srpe, logged_at, and
    date, sport, intensity_band, moving_min, missing), or None: none stored, or the switch off. equipment is None
    when never given (nothing declared) and [] when the athlete said none was used. May raise the store's
    StoreError or ValueError for a bad id."""
    st = _store(store)
    if st is None:
        return None
    row = st.activity_feedback(account_fp, check_activity_id(activity_id))
    return record(row) if row is not None else None


def rpe_history(
    account_fp: str,
    sport: str,
    band: str,
    *,
    before: Optional[dt.date] = None,
    days: int = HISTORY_DAYS,
    limit: int = HISTORY_LIMIT,
    exclude_activity_id: Optional[int] = None,
    store: Any = None,
) -> List[Dict[str, Any]]:
    """The athlete's earlier records of one sport (SPORTS) and intensity band (BANDS), newest first: each
    {"activity_id", "date", "rpe", "srpe", "moving_min"}, of the `days` days up to the day before `before`
    (default: up to today in REPORT_TZ), at most `limit`, without `exclude_activity_id`. [] with the switch
    off. The caller decides what "usual" means (for example the median of these rpe)."""
    if sport not in SPORTS or band not in BANDS:
        raise ActivityFeedbackError("rpe_history: sport and band must be from SPORTS and BANDS")
    st = _store(store)
    if st is None:
        return []
    last = before - dt.timedelta(days=1) if before is not None else sc.today_local(sc.zone())
    first = last - dt.timedelta(days=max(0, int(days)))
    rows = st.activity_rpe_history(account_fp, sport, band, first, last)
    out: List[Dict[str, Any]] = []
    for row in rows:
        if exclude_activity_id is not None and row.get("activity_id") == exclude_activity_id:
            continue
        r = record(row)
        out.append({k: r[k] for k in ("activity_id", "date", "rpe", "srpe", "moving_min")})
        if len(out) >= max(0, int(limit)):
            break
    return out


def sort_history(rows: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Rows newest first (day, then activity id), as both stores answer activity_rpe_history."""

    def key(r: Mapping[str, Any]) -> Tuple[dt.date, int]:
        day = r.get("day")
        return (day if isinstance(day, dt.date) else dt.date.min, int(r.get("activity_id") or 0))

    return [dict(r) for r in sorted(rows, key=key, reverse=True)]
