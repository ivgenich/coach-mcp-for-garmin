"""The plan store's checks before any SQL runs: links and feedback (Stage 3), weekly changes (Stage 4), tokens,
sessions per day and workout rows (Stage 2)."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import re
import secrets
from typing import Any, Dict, Iterator, List, Mapping, Optional, Set, Tuple

import wire

from plan_store.base import (
    ACTIVITY_FEEDBACK_DAYS,
    DAY_FEEDBACK_DAYS,
    HASH_RE,
    STATUSES,
    StoreError,
    WORKOUT_STATES,
    _fp,
    _json,
    check_plan_id,
)


# --- Stage 3 checks: links and feedback -----------------------------------------------------------------------
# A session tracked in the app only (its link to a finished activity), never sent to Garmin: plan_tracking
# stores it so a plan works without Garmin writes. A later Garmin write of the same session takes the row over.
LOCAL_STATE = "local"
# done or partial (a day early or late: _early, _late), replaced (another sport that day), missed.
LINK_STATUSES = ("done", "done_early", "done_late", "partial", "partial_early", "partial_late", "replaced", "missed")
# log_feedback's fixed pain locations: no free text is stored.
PAIN_LOCATIONS = (
    "none",
    "foot",
    "ankle",
    "achilles",
    "calf",
    "shin",
    "knee",
    "hamstring",
    "quad",
    "hip",
    "glute",
    "lower_back",
    "other",
    # v4 (1.2.0): where a ride or a swim hurts
    "shoulder",
    "neck",
    "elbow",
    "wrist",
    "upper_back",
)


def _small_int(value: Any, low: int, high: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"plans: {name} must be a whole number from {low} to {high}")
    return value


def _activity_id(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 2**63:
        raise ValueError("plans: an activity id is a positive whole number")
    return value


def key_ok(value: Any, *, retired: bool = True) -> bool:
    """True for a session key (SESSION_KEY_RE, its eight digits a real date) or, with `retired`, a retired row's
    key (WORKOUT_KEY_RE: "<session key>~<hash8>" or "~<hash8>-<n>")."""
    if not isinstance(value, str) or not (WORKOUT_KEY_RE if retired else SESSION_KEY_RE).fullmatch(value):
        return False
    try:
        dt.datetime.strptime(value[:8], "%Y%m%d")
    except ValueError:
        return False
    return True


def check_workout_key(value: Any) -> str:
    if not key_ok(value):
        raise ValueError("plans: a workout key is a session key such as 20261206-run")
    return str(value)


def check_link(link: Any) -> Dict[str, Any]:
    """One save_links item, checked: workout_key, date_local, role, dto_hash, linked_activity_id, link_status."""
    if not isinstance(link, dict):
        raise ValueError("plans: a link must be an object")
    day = link.get("date_local")
    if not isinstance(day, dt.date) or isinstance(day, dt.datetime):
        raise ValueError("plans: a link's date_local must be a date")
    role = link.get("role")
    if not isinstance(role, str) or not ROLE_RE.fullmatch(role):
        raise ValueError("plans: a link's role must be a plan role")
    dto_hash = link.get("dto_hash")
    if not isinstance(dto_hash, str) or not HASH_RE.fullmatch(dto_hash):
        raise ValueError("plans: a link's dto_hash must be 64 hex characters")
    status = link.get("link_status")
    if status is not None and status not in LINK_STATUSES:
        raise ValueError("plans: unknown link status")
    return {
        "workout_key": check_workout_key(link.get("workout_key")),
        "date_local": day,
        "role": role,
        "dto_hash": dto_hash,
        "linked_activity_id": _activity_id(link.get("linked_activity_id")),
        "link_status": status,
    }


class FeedbackError(ValueError):
    """A feedback update that does not make a whole record (a fixed text, never a value)."""

    __module__ = "plan_store"  # log lines name it module.Class (log_privacy): the same in every file of the package


def merge_feedback(
    old: Optional[Mapping[str, Any]], rpe: Any = None, pain: Any = None, pain_location: Any = None, sharp: Any = None
) -> Tuple[int, int, str, bool]:
    """The record a feedback call leaves: the fields given (not None) over the stored ones (old), the others kept.
    A first record needs rpe (pain 0 by default); pain set to 0 clears the location and sharp unless they are
    given. Raises FeedbackError when the result is not a whole record, ValueError (check_feedback) on a bad
    value."""
    if rpe is None and pain is None and pain_location is None and sharp is None:
        raise FeedbackError("give rpe, pain, pain_location or sharp")
    if old is None and rpe is None:
        raise FeedbackError("the first feedback for a session needs rpe")
    was = (
        (None, 0, "none", False)
        if old is None
        else (
            old.get("rpe"),
            int(old.get("pain") or 0),
            str(old.get("pain_location") or "none"),
            bool(old.get("sharp")),
        )
    )
    cleared = pain == 0
    merged = (
        was[0] if rpe is None else rpe,
        was[1] if pain is None else pain,
        pain_location if pain_location is not None else ("none" if cleared else was[2]),
        sharp if sharp is not None else (False if cleared else was[3]),
    )
    out = check_feedback(*merged)
    if out[1] == 0 and (out[2] != "none" or out[3]):
        raise FeedbackError("with pain 0, pain_location must be none and sharp false")
    if out[1] > 0 and out[2] == "none":
        raise FeedbackError("with pain above 0, give pain_location")
    return out


def check_feedback(rpe: Any, pain: Any, pain_location: Any, sharp: Any) -> Tuple[int, int, str, bool]:
    """(rpe 1-10, pain 0-10, one of PAIN_LOCATIONS, sharp) or ValueError with a fixed text."""
    rpe = _small_int(rpe, 1, 10, "rpe")
    pain = _small_int(pain, 0, 10, "pain")
    if not isinstance(pain_location, str) or pain_location not in PAIN_LOCATIONS:
        raise ValueError("plans: unknown pain location")
    if not isinstance(sharp, bool):
        raise ValueError("plans: sharp must be true or false")
    return rpe, pain, pain_location, sharp


def _check_given(rpe: Any, pain: Any, pain_location: Any, sharp: Any) -> None:
    """The values given (not None) of a feedback call, each checked as check_feedback does, before any read."""
    if rpe is not None:
        _small_int(rpe, 1, 10, "rpe")
    if pain is not None:
        _small_int(pain, 0, 10, "pain")
    if pain_location is not None and (not isinstance(pain_location, str) or pain_location not in PAIN_LOCATIONS):
        raise ValueError("plans: unknown pain location")
    if sharp is not None and not isinstance(sharp, bool):
        raise ValueError("plans: sharp must be true or false")


DAY_FEEDBACK_KEYS = ("day", "rpe", "pain", "pain_location", "sharp", "created_at", "updated_at")


def _day_args(account_fp: Any, day: Any) -> Tuple[str, dt.date]:
    return _fp(account_fp), _date_arg(day, "day")


def _day_cutoff(now: dt.datetime) -> dt.date:
    """Feedback by date before this day is swept (DAY_FEEDBACK_DAYS after its day)."""
    return (now - dt.timedelta(days=DAY_FEEDBACK_DAYS)).date()


def _activity_cutoff(now: dt.datetime) -> dt.date:
    """Activity feedback of an activity before this day is swept (ACTIVITY_FEEDBACK_DAYS after the activity's day,
    or after the day it was logged when Garmin gave no date)."""
    return (now - dt.timedelta(days=ACTIVITY_FEEDBACK_DAYS)).date()


def _activity_args(account_fp: Any, activity_id: Any) -> Tuple[str, int]:
    import activity_feedback as af

    if isinstance(activity_id, bool) or not isinstance(activity_id, int):
        raise ValueError("plans: an activity id is a positive whole number")
    return _fp(account_fp), af.check_activity_id(activity_id)


def _activity_given(rpe: Any, equipment: Any, lengths_override: Any) -> Dict[str, Any]:
    import activity_feedback as af

    given: Dict[str, Any] = {}
    if rpe is not None:
        given["rpe"] = af.check_rpe(rpe)
    if equipment is not None:
        given["equipment"] = af.check_equipment(equipment)
    if lengths_override is not None:
        given["lengths_override"] = af.check_lengths(lengths_override)
    return given


def _activity_row(
    old: Optional[Mapping[str, Any]], facts: Mapping[str, Any], given: Mapping[str, Any], activity_id: int
) -> Dict[str, Any]:
    """The row a save leaves: the values given over the stored ones (activity_feedback.merge), and Garmin's facts
    of this call, a fact it did not give this time kept from the stored row."""
    import activity_feedback as af

    new = af.check_facts(facts)
    was = old or {}
    row = {k: new[k] if new[k] is not None else was.get(k) for k in ("day", "sport", "band", "moving_s")}
    row.update(af.merge(old, given))
    row["activity_id"] = activity_id
    return row


# --- Stage 4 checks: weekly changes ----------------------------------------------------------------------------
# plan_review's proposals: a change id (c + 16 hex, derived from the plan, the week and the rule), a kind from
# CHANGE_KINDS, from/to values and evidence as small JSON objects of numbers, dates and enums, and a reason the
# server built (printable ASCII, no caller text). Status only moves forward: proposed -> approved -> applied.
CHANGE_ID_RE = wire.CHANGE_ID_RE
CHANGE_STATUSES = ("proposed", "approved", "applied")
CHANGE_KINDS = (
    "repeat_volume",
    "early_deload",
    "long_run_km",
    "easy_band",
    "cut_week",
    "threshold_retest",
    "hold_progression",
    "drop_quality",
    "cap_after_missed_week",
    "easy_today",
    "pain_advice",
    # v4 step E: rule A3 for a ride (minutes) and a swim (metres)
    "long_ride_min",
    "long_swim_m",
)
MAX_CHANGE_JSON_BYTES = 8_000
MAX_CHANGES = 40
_REASON_RE = re.compile(r"[ -~]{1,400}", re.ASCII)


def check_change_id(value: Any) -> str:
    if not isinstance(value, str) or not CHANGE_ID_RE.fullmatch(value):
        raise ValueError("plans: a change id is c and 16 hex characters")
    return value


def _small_json(value: Any, name: str) -> Dict[str, Any]:
    out = _json(value, name)
    if len(json.dumps(out, sort_keys=True).encode("utf-8")) > MAX_CHANGE_JSON_BYTES:
        raise ValueError(f"plans: {name} is too large")
    return out


def check_change(change: Any) -> Dict[str, Any]:
    """One save_changes item, checked: change_id, kind, from_value, to_value, reason, evidence."""
    if not isinstance(change, dict):
        raise ValueError("plans: a change must be an object")
    if change.get("kind") not in CHANGE_KINDS:
        raise ValueError("plans: unknown change kind")
    reason = change.get("reason")
    if not isinstance(reason, str) or not _REASON_RE.fullmatch(reason):
        raise ValueError("plans: a change reason is printable text of at most 400 characters")
    return {
        "change_id": check_change_id(change.get("change_id")),
        "kind": str(change["kind"]),
        "from_value": _small_json(change.get("from_value") or {}, "from_value"),
        "to_value": _small_json(change.get("to_value") or {}, "to_value"),
        "reason": reason,
        "evidence": _small_json(change.get("evidence") or {}, "evidence"),
    }


def _change_status(status: Any) -> str:
    if status not in CHANGE_STATUSES:
        raise ValueError("plans: unknown change status")
    return str(status)


def _date_arg(value: Any, name: str) -> dt.date:
    if not isinstance(value, dt.date) or isinstance(value, dt.datetime):
        raise ValueError(f"plans: {name} must be a date")
    return value


def _change_ids(values: Any) -> List[str]:
    ids = [check_change_id(v) for v in values or []]
    if len(ids) > MAX_CHANGES:
        raise ValueError("plans: too many change ids")
    return sorted(set(ids))


def _checked_changes(changes: Any) -> List[Dict[str, Any]]:
    items = [check_change(c) for c in changes or []]
    if len(items) > MAX_CHANGES:
        raise ValueError("plans: too many changes")
    return items


def fingerprint(salt_hex: str, profile_id: Any) -> str:
    """history_store.fingerprint: HMAC-SHA256(salt, profile id), 64 hex."""
    return hmac.new(bytes.fromhex(salt_hex), str(profile_id).strip().encode("utf-8"), hashlib.sha256).hexdigest()


def _active_only(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """get_plan(account_fp)'s row when it is the active plan (get_plan lists the active plan first), else None."""
    return row if row is not None and row.get("status") == "active" else None


# --- Stage 2: tokens and workout rows -------------------------------------------------------------------------
# A token is "<ct1|at1|xt1>." + 24 random bytes in URL-safe base64 (32 characters); only its SHA-256 is stored,
# with the plan, the version, the action and the exact ordered ops it allows (and their hash). First use within
# TOKEN_FIRST_USE of issue; from the first use on, resumable for TOKEN_RESUME (expires_at moves then). A token
# that is done replays its stored result.

TOKEN_RE = wire.TOKEN_RE
TOKEN_PREFIXES = {"commit": "ct1", "apply": "at1", "cancel": "xt1"}
TOKEN_STATUSES = ("issued", "running", "partial", "done", "expired")
# claim_token moves only these to running: never a token another call finished (done) or one retired (expired).
CLAIMABLE = ("issued", "running", "partial")
TOKEN_FIRST_USE = dt.timedelta(minutes=30)
TOKEN_RESUME = dt.timedelta(hours=24)
# A session key is the day the plan placed the session and its slot (plan_engine.session_key): it does not move
# when the plan is rebuilt on a later day. A retired row (replaced by a new workout) keeps "~<hash8>[-<n>]" after it.
# The slots are plan_sports.SESSION_SLOTS (1.2.0 adds bike, swim and brick; the sport is read from the key, so the
# stored rows need no migration).
SESSION_KEY_RE = wire.SESSION_KEY_RE
WORKOUT_KEY_RE = re.compile(r"[0-9]{8}-(run|race|b|bike|swim|brick)(~[0-9a-f]{8}(-[1-9][0-9]{0,2})?)?", re.ASCII)
ROLE_RE = re.compile(r"[a-z_]{1,16}", re.ASCII)
MAX_GARMIN_ID = 2**63 - 1  # the bigint columns of plan_workouts (003) hold no larger id

# --- sessions per day (v4, 1.2.0) ------------------------------------------------------------------------------
# A day of a plan holds at most one session per key slot, at most one run (slots "run" and "brick" together: the
# run of a brick is the day's run) and at most MAX_SESSIONS_PER_DAY sessions. check_day_sessions holds every
# version body to that before it is stored (save_preview) and every plan to it before its writes (plan_writes.
# commit_ops). It counts only sessions with a session key (SESSION_KEY_RE), by the day in the key (the day the plan
# placed the session): a moved session keeps its key, and a rebuilt plan may keep a moved session next to a fresh
# one on one date (tracking matches both), so the session's "date" is not what is counted. The engine's own
# invariants (one_run_per_day, max_sessions_per_day) judge the planned dates.
MAX_SESSIONS_PER_DAY = 2
RUN_SLOTS = ("run", "brick")


def _body_sessions(body: Any) -> Iterator[Mapping[str, Any]]:
    weeks = body.get("weeks") if isinstance(body, Mapping) else None
    for w in weeks if isinstance(weeks, list) else []:
        sessions = w.get("sessions") if isinstance(w, Mapping) else None
        for s in sessions if isinstance(sessions, list) else []:
            if isinstance(s, Mapping):
                yield s


def day_session_problems(body: Any) -> List[str]:
    """What breaks the sessions-per-day rule in a plan body (fixed texts with the day, no other value): [] when
    every day holds at most one session per slot, at most one run (-run and -brick) and at most two sessions."""
    by_day: Dict[str, List[str]] = {}
    keys: Set[str] = set()
    problems: List[str] = []
    for s in _body_sessions(body):
        key = s.get("key")
        if not isinstance(key, str) or not SESSION_KEY_RE.fullmatch(key):
            continue
        day = f"{key[:4]}-{key[4:6]}-{key[6:8]}"
        if key in keys:  # one session per slot a day: a key is its day and its slot
            problems.append(f"{day}: a session key appears twice")
            continue
        keys.add(key)
        by_day.setdefault(day, []).append(key[9:])
    for day, slots in sorted(by_day.items()):
        if sum(1 for slot in slots if slot in RUN_SLOTS) > 1:
            problems.append(f"{day}: more than one run (a brick run counts as the day's run)")
        if len(slots) > MAX_SESSIONS_PER_DAY:
            problems.append(f"{day}: more than {MAX_SESSIONS_PER_DAY} sessions")
    return problems


def check_day_sessions(body: Any) -> None:
    """ValueError with a plain text when day_session_problems finds anything (the first problem)."""
    problems = day_session_problems(body)
    if problems:
        raise ValueError(f"plans: a day holds too many sessions ({problems[0]})")


class TokenRefused(LookupError):
    """A token that cannot be used now; .reason is one of unknown, expired, done_elsewhere (fixed words)."""

    __module__ = "plan_store"  # log lines name it module.Class (log_privacy): the same in every file of the package

    def __init__(self, reason: str) -> None:
        super().__init__(f"plans: token refused ({reason})")
        self.reason = reason


class PlanConflict(StoreError):
    """Another plan of this account is already active (a fixed text)."""

    __module__ = "plan_store"  # log lines name it module.Class (log_privacy): the same in every file of the package


def new_token(action: str) -> str:
    return f"{TOKEN_PREFIXES[action]}." + base64.urlsafe_b64encode(secrets.token_bytes(24)).decode("ascii")


def check_token(value: Any, action: Optional[str] = None) -> str:
    if not isinstance(value, str) or not TOKEN_RE.fullmatch(value):
        raise ValueError("plans: a token is ct1./at1./xt1. and 32 characters")
    if action is not None and not value.startswith(TOKEN_PREFIXES[action] + "."):
        raise ValueError("plans: this token is for another action")
    return value


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def ops_digest(ops: Any) -> str:
    return hashlib.sha256(json.dumps(ops, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _token_args(plan_id: Any, version: Any, action: Any, ops: Any) -> Tuple[str, int, str, Dict[str, Any]]:
    pid = check_plan_id(plan_id)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ValueError("plans: a token needs the plan version")
    if action not in TOKEN_PREFIXES:
        raise ValueError("plans: unknown token action")
    return pid, version, action, _json(ops, "ops")


def _token_status(status: Any) -> str:
    if status not in TOKEN_STATUSES:
        raise ValueError("plans: unknown token status")
    return str(status)


def _plan_status(status: Any) -> str:
    if status not in STATUSES:
        raise ValueError("plans: unknown status")
    return str(status)


def _token_checked(row: Optional[Dict[str, Any]], plan_id: str, action: str, now: dt.datetime) -> Dict[str, Any]:
    """The token row when it may be used now (status done: to replay its result), else TokenRefused."""
    if row is None or row["plan_id"] != plan_id or row["action"] != action:
        raise TokenRefused("unknown")
    if row["status"] == "done":
        return row
    if row["status"] == "expired" or now > row["expires_at"]:
        raise TokenRefused("expired")
    return row


def _garmin_id(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= MAX_GARMIN_ID:
        raise ValueError("plans: a Garmin id is a positive whole number")
    return value


def _workout_args(row: Mapping[str, Any]) -> Dict[str, Any]:
    """The columns of one plan_workouts row, each checked (never the value in the error)."""
    key = row.get("workout_key")
    if not key_ok(key):
        raise ValueError("plans: a workout key looks like 20261206-run")
    version = row.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ValueError("plans: a workout needs its plan version")
    day = row.get("date_local")
    if not isinstance(day, dt.date) or isinstance(day, dt.datetime):
        raise ValueError("plans: date_local must be a date")
    role = row.get("role")
    if not isinstance(role, str) or not ROLE_RE.fullmatch(role):
        raise ValueError("plans: a role is a short lower-case word")
    digest = row.get("dto_hash")
    if not isinstance(digest, str) or not HASH_RE.fullmatch(digest):
        raise ValueError("plans: dto_hash must be 64 hex characters")
    state = row.get("state")
    if state not in WORKOUT_STATES:
        raise ValueError("plans: unknown workout state")
    return {
        "workout_key": key,
        "version": version,
        "date_local": day,
        "role": role,
        "dto_hash": digest,
        "state": state,
        "garmin_workout_id": _garmin_id(row.get("garmin_workout_id")),
        "garmin_schedule_id": _garmin_id(row.get("garmin_schedule_id")),
    }
