"""The plan store's states and limits, its errors, the PlanStore interface and the basic checks (plan id,
account fingerprint, JSON size, version arguments)."""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import secrets
from typing import Any, Dict, List, Mapping, Optional, Protocol, Tuple

import pg_store


LOG = logging.getLogger("garmin_ext.plans")

SCHEMA = "history"
PLAN_ID_RE = re.compile(r"^[0-9a-f]{32}$")
FP_RE = re.compile(r"^[0-9a-f]{64}$")
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
STATUSES = ("draft", "active", "cancelled", "finished")
OPEN_STATUSES = ("draft", "active")
WORKOUT_STATES = (
    "pending",
    "uploading",
    "uploaded",
    "scheduling",
    "scheduled",
    "conflict",
    "unscheduling",
    "unscheduled",
    "deleting",
    "deleted",
    "unknown",
    "failed",
    "local",
)
# Our workouts that may still be on the Garmin calendar.
LIVE_STATES = ("uploading", "uploaded", "scheduling", "scheduled", "unscheduling", "unknown")
# The rows `launch.py --plan-cleanup` deletes (with a Garmin id, unlinked, from a day on): HISTORY_FORGET is
# refused while live_workouts(on_or_after=today) counts any, since the forget drops the rows that find them.
# Rows a crash left mid-request (uploading, scheduling) with a workout id are on Garmin too (1.4.1 review C23:
# the forget guard counted without them, while plan_writes.cleanup deleted them).
CLEANUP_STATES = (
    "uploaded",
    "scheduled",
    "unscheduling",
    "unscheduled",
    "deleting",
    "unknown",
    "uploading",
    "scheduling",
)
META_SALT = "fp_salt"  # history_store.META_SALT: the same salt, so the fingerprints agree
META_ACCOUNT = "account_fp"  # history_store.META_ACCOUNT: the account the history index belongs to
META_MISMATCH = "account_mismatch"  # history_store.META_MISMATCH: "yes" while Garmin is another account
META_INSTALL_TAG = "plan_install_tag"
MAX_JSON_BYTES = 1_000_000
DRAFT_DAYS = 30
ENDED_DAYS = 392
TOKEN_DAYS = 7
DAY_FEEDBACK_DAYS = ENDED_DAYS  # feedback by date (D7, 1.2.5): kept as long as an ended plan's
ACTIVITY_FEEDBACK_DAYS = ENDED_DAYS  # activity feedback (1.4.0): as feedback by date and the history index
# save_activity_feedback's pg_advisory_xact_lock(ACTIVITY_LOCK_CLASS, hashtext(account:activity)), as
# checkin_store.SAVE_LOCK_CLASS: two first saves of one activity merge one after the other (FOR UPDATE locks no row
# that does not exist yet). A hash collision only makes two saves wait for each other.
ACTIVITY_LOCK_CLASS = 0x61637466  # "actf"


class StoreError(pg_store.StoreErrorBase):
    """A plan, check-in or analysis database failure, with a fixed text (pg_store.StoreErrorBase). Not
    history_store.StoreError: `except StoreError` here does not catch a history failure."""

    __module__ = "plan_store"  # log lines name it module.Class (log_privacy): the same in every file of the package


class PlanNotFound(LookupError):
    """No such plan for this account (a fixed text)."""

    __module__ = "plan_store"  # log lines name it module.Class (log_privacy): the same in every file of the package


class PlanStore(Protocol):
    """What the plan tools, tracking, review and writes call on a plan store: every public method the two
    stores share. test_plan_store.ProtocolIsComplete holds both stores to these names and parameters; mypy
    checks the callers that type their store with it (plan_tracking, plan_tools, plan_review_tools,
    plan_activate, plan_writes)."""

    def ready(self) -> bool: ...
    def account_fp(self, profile_id: Any) -> str: ...
    def install_tag(self) -> str: ...
    def save_preview(
        self,
        account_fp: str,
        plan_id: Optional[str],
        race_date: dt.date,
        rules_version: int,
        inputs: Dict[str, Any],
        body: Dict[str, Any],
        content_hash: str,
        adopt: bool = True,
        reopen_since: Optional[dt.date] = None,
    ) -> Tuple[str, int, bool]: ...
    def adopt_version(self, plan_id: str, version: int) -> bool: ...
    def history_account(self) -> Optional[str]: ...
    def get_plan(self, account_fp: str, plan_id: Optional[str] = None) -> Optional[Dict[str, Any]]: ...
    def workouts(self, plan_id: str) -> List[Dict[str, Any]]: ...
    def live_workouts(self, on_or_after: Optional[dt.date] = None) -> int: ...
    def retention(self, now: Optional[dt.datetime] = None, *, conn: Any = None) -> Dict[str, int]: ...
    def finish_past(self, today: dt.date, account_fp: Optional[str] = None) -> int: ...
    def move_plan(self, plan_id: str, status: str, today: Optional[dt.date] = None) -> None: ...
    # Stage 3: tracking links and feedback.
    def tracked_plan(self, account_fp: str) -> Optional[Dict[str, Any]]: ...
    def save_links(
        self, plan_id: str, version: int, links: List[Dict[str, Any]], checked_at: Optional[dt.datetime] = None
    ) -> int: ...
    def save_feedback(
        self,
        plan_id: str,
        workout_key: str,
        rpe: Optional[int] = None,
        pain: Optional[int] = None,
        pain_location: Optional[str] = None,
        sharp: Optional[bool] = None,
    ) -> bool: ...
    def feedback(self, plan_id: str) -> List[Dict[str, Any]]: ...
    def save_day_feedback(
        self,
        account_fp: str,
        day: dt.date,
        rpe: Optional[int] = None,
        pain: Optional[int] = None,
        pain_location: Optional[str] = None,
        sharp: Optional[bool] = None,
    ) -> bool: ...
    def day_feedback(self, account_fp: str, date_from: dt.date, date_to: dt.date) -> List[Dict[str, Any]]: ...
    def clear_day_feedback(self, account_fp: str, day: dt.date) -> bool: ...
    # 1.4.5: the dates a red flag was logged for (red_flag_days.py).
    def mark_red_flag(self, account_fp: Any, source: str, day: Any, reported: Any) -> None: ...
    def red_flag_held(self, account_fp: Any, day: Any) -> Tuple[str, ...]: ...
    def clear_red_flag(self, account_fp: Any, source: str, day: Any = None) -> None: ...
    # 1.4.0 (ACTIVITY_FEEDBACK=on): how one Garmin activity felt (activity_feedback.py).
    def save_activity_feedback(
        self,
        account_fp: str,
        activity_id: int,
        facts: Mapping[str, Any],
        rpe: Optional[int] = None,
        equipment: Optional[List[str]] = None,
        lengths_override: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[bool, Dict[str, Any]]: ...
    def activity_feedback(self, account_fp: str, activity_id: int) -> Optional[Dict[str, Any]]: ...
    def activity_rpe_history(
        self, account_fp: str, sport: str, band: str, date_from: dt.date, date_to: dt.date
    ) -> List[Dict[str, Any]]: ...
    def clear_activity_feedback(self, account_fp: str, activity_id: int) -> bool: ...
    def links(self, plan_id: str) -> List[Dict[str, Any]]: ...
    def save_changes(
        self, plan_id: str, week_start: dt.date, changes: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]: ...
    def changes_of(
        self, plan_id: str, change_ids: Optional[List[str]] = None, week_start: Optional[dt.date] = None
    ) -> List[Dict[str, Any]]: ...
    def set_change_status(self, plan_id: str, change_ids: List[str], status: str) -> int: ...
    # Stage 2: write tokens and the Garmin workout rows (plan_writes).
    def now(self) -> dt.datetime: ...
    def issue_token(self, plan_id: str, version: int, action: str, ops: Dict[str, Any]) -> Tuple[str, dt.datetime]: ...
    def token_row(self, token: str, plan_id: str, action: str) -> Dict[str, Any]: ...
    def claim_token(self, token: str) -> bool: ...
    def finish_token(self, token: str, status: str, result: Dict[str, Any]) -> None: ...
    def write_rows(self, plan_id: str) -> List[Dict[str, Any]]: ...
    def all_write_rows(self) -> List[Dict[str, Any]]: ...
    def put_workout(self, plan_id: str, row: Mapping[str, Any]) -> None: ...


# --- checks ---------------------------------------------------------------------------------------------------


def _small_version(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 1_000_000:
        raise ValueError("plans: a plan version is a whole number from 1")
    return value


def _version_race(version_row: Mapping[str, Any], default: Any) -> Any:
    """The race date a stored version was built for (its inputs), else `default`."""
    inputs = version_row.get("inputs") if isinstance(version_row, Mapping) else None
    try:
        if not isinstance(inputs, Mapping):
            return default
        # 1.2.2: a fitness plan's inputs have no race_date; the plan runs to its end_date
        return dt.date.fromisoformat(str(inputs.get("race_date") or inputs["end_date"]))
    except (KeyError, ValueError):
        return default


def check_plan_id(value: Any) -> str:
    if not isinstance(value, str) or not PLAN_ID_RE.fullmatch(value):
        raise ValueError("plans: a plan id is 32 hex characters")
    return value


def _fp(value: Any) -> str:
    if not isinstance(value, str) or not FP_RE.fullmatch(value):
        raise ValueError("plans: account fingerprint must be 64 hex characters")
    return value


def _account_or_none(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and FP_RE.fullmatch(value) else None


def _json(value: Any, name: str) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"plans: {name} must be an object")
    try:
        text = json.dumps(value, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError):
        raise ValueError(f"plans: {name} must be plain JSON") from None
    if len(text.encode("utf-8")) > MAX_JSON_BYTES:
        raise ValueError(f"plans: {name} is too large")
    return dict(json.loads(text))


def _version_args(race_date: Any, rules_version: Any, content_hash: Any) -> Tuple[dt.date, int, str]:
    if not isinstance(race_date, dt.date) or isinstance(race_date, dt.datetime):
        raise ValueError("plans: race_date must be a date")
    if isinstance(rules_version, bool) or not isinstance(rules_version, int) or not 1 <= rules_version <= 999:
        raise ValueError("plans: rules_version must be a small whole number")
    if not isinstance(content_hash, str) or not HASH_RE.fullmatch(content_hash):
        raise ValueError("plans: content_hash must be 64 hex characters")
    return race_date, rules_version, content_hash


def new_plan_id() -> str:
    return secrets.token_hex(16)


def _profile(profile_id: Any) -> str:
    if isinstance(profile_id, bool) or not isinstance(profile_id, (int, str)) or not str(profile_id).strip():
        raise ValueError("plans: a Garmin profile id is required")
    return str(profile_id).strip()


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)
