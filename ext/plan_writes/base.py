"""Plan writes: the limits, notes, refusal reasons, failures and the write helper (one thread per request)."""

from __future__ import annotations

import contextvars
import datetime as dt
import inspect
import logging
import re
import threading
import time
from typing import Any, Callable, Dict, Optional, Set, Tuple

import plan_store as ps
import status_common as sc
import tool_errors


log = logging.getLogger("garmin_ext.plans")

MAX_WRITES = 8
REQUEST_TIMEOUT = (5.0, 8.0)  # requests' connect and read timeouts for one write
REQUEST_JOIN_S = 15.0  # how long the helper waits for one write thread
WRITE_START_S = 15.0  # no write starts later than this into the call (30 s budget)
SPACING_S = 1.0
QUARANTINE = dt.timedelta(minutes=2)
RETRY_AFTER_RATE_S = 900
RETRY_AFTER_UNKNOWN_S = 180
RETRY_AFTER_NETWORK_S = 60
LIBRARY_LIMIT = 100  # one page of the workout library listing
LIBRARY_MAX_PAGES = 20  # at most this many pages (2000 workouts) are read for one check
COMMIT_DAYS_DEFAULT = 7
COMMIT_DAYS_MAX = 21
MARKER_HEAD = "coach-mcp"
CREATE_STATES = ("pending", "conflict", "failed", "local")  # local: tracked in the app only (Stage 3)
ON_GARMIN = ("uploaded", "scheduled", "unscheduling", "unscheduled", "deleting")
# A row whose workout is (or may be) on Garmin: commit_ops never replaces one dated today or earlier.
LIVE_ROW_STATES = ON_GARMIN + ("unknown", "uploading", "scheduling")
MAYBE, NEVER_SENT, REJECTED, RATE, GONE = "maybe", "never_sent", "rejected", "rate_limited", "gone"
REASON_RETIRED_KEPT = "replaced; its old workout stays until the next plan_preview and plan_commit delete it"

NOTE_DONE = "Every write of this token is done. The same token again changes nothing."
NOTE_DONE_FAILED_DELETES = (
    "The plan's sessions of this token are on Garmin, but Garmin refused deleting the replaced workouts in "
    "failed[]: they stay on the calendar. A later plan_commit tries again, or the user can delete them in Garmin "
    "Connect. The same token again changes nothing."
)
NOTE_REFUSED_CREATES = (
    "Garmin refused writing the sessions in failed[]: those days are not on the Garmin calendar. Tell the user. "
    "Calling this tool again with the same token tries them once more; plan_preview offers them again later."
)
NOTE_PARTIAL = (
    "Not every write is done yet ({why}). Call this tool again with the same token{when}; the server "
    "continues where it stopped and writes nothing twice."
)
# A write of an earlier call is in quarantine: it may have landed (eval L12, live run 20261125T200810Z: the
# model told the user that session was "not written yet").
WHY_WAITING = (
    "a write of an earlier call may or may not have reached Garmin and is still being checked: tell "
    "the user its outcome is not known yet"
)
NOTE_UNKNOWN = (
    "A write may or may not have reached Garmin. Some Garmin changes may have been made: call plan_get "
    "before calling this tool again, and call no other write tool. Then call it with the same token in "
    "{minutes} minutes: the server checks Garmin first and writes nothing twice."
)
NOTE_DECLINED = (
    "The user declined the confirmation: nothing was written. Do not call this tool again unless the "
    "user asks; the token stays valid until it expires."
)
NOTE_REFUSED = "Nothing was written to Garmin by this call."
NOTE_SCOPE = (
    "Nothing was written: this connection may not change Garmin. The owner must reconnect the connector "
    "and approve Garmin writes on the consent page; the static bearer token never may."
)
# 1.4.6: plan_commit on a day a red flag was logged, and a plan_preview's commit object on that day.
NOTE_RED_FLAG_COMMIT = (
    "Say red_flag_note first, word for word. A red flag was logged today, so today's session is not written: nothing was "
    "written to Garmin by this call. For the later days call plan_preview with this plan_id again; its new commit token "
    "leaves today out. Or preview and commit tomorrow."
)
NOTE_TODAY_LEFT_OUT = (
    "Say red_flag_note first, word for word. A red flag was logged today, so this commit leaves today's session out."
)
WHY_ONLY_TODAY = (
    "today's session is the only one left to write, and a red flag was logged today: preview again tomorrow"
)
REFUSED_REASONS = {
    "no_write_permission": NOTE_SCOPE,
    "unknown_token": "This token is not valid for this plan and action. Call plan_preview (or plan_cancel) again.",
    "expired": "This token has expired. Call plan_preview (or plan_cancel without a token) again for a new one.",
    "superseded": "The plan changed after this token was issued. Call plan_preview again and get a new approval.",
    "unknown_plan": "There is no open plan with this plan_id.",
    "other_account": "The plan belongs to another Garmin account than the one this server reads now.",
    "another_plan_active": "Another plan of this account is active on Garmin: cancel it with plan_cancel first.",
    "calendar_changed": (
        "The Garmin calendar changed since the preview: a new hard or long session sits next to a "
        "planned hard or long day. Call plan_preview again."
    ),
    "calendar_unreadable": "The Garmin calendar could not be read, so nothing was scheduled. Try again later.",
    "garmin_unreadable": "Garmin did not answer the checks before writing. Try again later.",
    "plan_changed": (
        "The plan changed while this write waited for the confirmation (a new version was stored, "
        "or the plan was started or stopped). Nothing was written by this call. Call plan_preview (or plan_cancel) "
        "again and get a new approval."
    ),
    "busy": "Another write for this plan is running. Wait a minute and call again with the same token.",
    "red_flag": (
        "Say red_flag_note first, word for word. A red flag was logged today, so the change to today's session is not "
        "made: nothing was written to Garmin by this call. For the changes of later days call plan_review_week again; "
        "its new token leaves today's out."
    ),
    "changes_mismatch": (
        "This apply token covers other changes than change_ids. Call plan_apply_changes with the "
        "apply.change_ids plan_review_week returned with the token, or for fewer changes call "
        "plan_preview with accept_changes and then plan_commit."
    ),
}


class BadInput(ValueError):
    """A bad argument; str() is a fixed detail without the value."""

    __module__ = "plan_writes"  # log lines name it module.Class (log_privacy): the same in every file of the package


def marker(tag: str, plan_id: str, key: str, dto_hash: str) -> str:
    return f"{MARKER_HEAD} {tag} {plan_id} {key} h{dto_hash[:8]}"


# --- failures ------------------------------------------------------------------------------------------------

_STATUS_RE = re.compile(r"API Error (\d{3})")


def _names(obj: Any) -> Set[str]:
    return {c.__name__ for c in type(obj).__mro__}


def classify(exc: BaseException) -> str:
    """never_sent, maybe, rejected, rate_limited or gone (404) for one failed write request."""
    names = _names(exc)
    if "GarminConnectTooManyRequestsError" in names:
        return RATE
    m = _STATUS_RE.search(str(exc))
    status = int(m.group(1)) if m else None
    if status == 429:
        return RATE
    if status == 404:
        return GONE
    if status is not None:
        return MAYBE if status >= 500 else REJECTED
    if names & {"GarminConnectAuthenticationError", "GarminPathRefused", "GarminMethodRefused", "ConnectTimeout"}:
        return NEVER_SENT
    reason = getattr(exc.args[0], "reason", None) if exc.args else None
    if reason is not None and "NewConnectionError" in _names(reason):
        return NEVER_SENT
    return MAYBE


def _note_group(group: Optional[str]) -> None:
    """Tell the call guard's capture (launch.call_tool) about a rate limit or a login failure."""
    note = getattr(sc, "_note_group", None)
    if callable(note):
        note(group)


def _group_of(exc: BaseException) -> Optional[str]:
    try:
        group: Optional[str] = tool_errors.classify_exception(exc)[0]
        return group
    except Exception:  # noqa: BLE001 - a failure that cannot be classified has no group
        return None


def _walk_to_raw(client: Any) -> Any:
    """The first object from `client` inward, through the wrappers' instance dicts (`_client`, then `client`),
    that has post and delete of its own; None when the walk ends first (a login still pending or failed)."""
    obj = client
    for _ in range(6):
        if obj is None:
            break
        if all(callable(inspect.getattr_static(obj, name, None)) for name in ("post", "delete")):
            return obj
        inner = vars(obj) if hasattr(obj, "__dict__") else {}
        obj = inner.get("_client", inner.get("client"))
    return None


def raw_client(client: Any) -> Any:
    """garminconnect's own HTTP client (Garmin.client, with post and delete) behind `client`: upstream's
    _GarminProxy around the pending-login holder around garminconnect.Garmin in the app, the Garmin itself in
    --plan-cleanup. Walks the wrappers through their instance dicts (`_client`, then `client`), as
    feature_startup.app_garmin_client does, so no wrapper's __getattr__ runs: since upstream #456 the proxy
    answers `client` with a second _GarminProxy, whose own request thread and rewritten exceptions would hide a
    still-running write from live_labels() and the library's error from classify(). While the login is pending
    there is nothing to walk to: `client.client` waits for it (or raises a failed login's error), and then the
    walk runs again, so a login that finishes meanwhile still gives the library's own client, not the proxy's.
    `client.client` itself only when the second walk finds nothing either."""
    found = _walk_to_raw(client)
    if found is not None:
        return found
    waited = getattr(client, "client", None)
    found = _walk_to_raw(client)
    return found if found is not None else waited


# --- the write helper ----------------------------------------------------------------------------------------

# The running write threads and their rows, keyed by the Thread object itself. Not by thread.ident: the OS
# gives an ended thread's ident to a new one, so a caller removing "its" ident after join could remove another
# request's running thread, and reconcile() would then take that request's `unknown` row for finished.
_LIVE: Dict[threading.Thread, str] = {}
_LIVE_LOCK = threading.Lock()


def live_labels() -> Set[str]:
    """The rows ("<plan_id>:<key>") whose write thread is still running in this process."""
    with _LIVE_LOCK:
        for thread in [t for t in _LIVE if not t.is_alive()]:
            del _LIVE[thread]
        return set(_LIVE.values())


def join_write_threads(timeout: float = 5.0) -> bool:
    """Wait for every registered write thread (tests, shutdown); True when none is left."""
    with _LIVE_LOCK:
        threads = list(_LIVE)
    end = time.monotonic() + timeout
    for t in threads:
        t.join(max(0.0, end - time.monotonic()))
    return not live_labels()


def run_request(fn: Callable[..., Any], label: str, join_s: float, *args: Any, **kwargs: Any) -> Tuple[str, Any]:
    """("ok", value), ("error", exception) or ("running", None) when the thread did not end within join_s: it
    stays in the registry, and its row must stay `unknown` until it ends."""
    box: Dict[str, Any] = {}
    ctx = contextvars.copy_context()

    def target() -> None:
        try:
            box["value"] = ctx.run(fn, *args, **kwargs)
        except BaseException as exc:  # noqa: BLE001 - handed back to the caller
            box["error"] = exc

    thread = threading.Thread(target=target, name="plan-write", daemon=True)
    with _LIVE_LOCK:
        thread.start()
        _LIVE[thread] = label
    thread.join(join_s)
    if thread.is_alive():
        return "running", None
    with _LIVE_LOCK:
        _LIVE.pop(thread, None)  # this request's own entry, whatever ident the thread had
    if "error" in box:
        return "error", box["error"]
    return "ok", box.get("value")


def _json_of(resp: Any) -> Any:
    if isinstance(resp, (dict, list)):
        return resp
    try:
        return resp.json()
    except Exception:  # noqa: BLE001 - an empty or non-JSON body
        return None


def _pos_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if 0 < n <= ps.MAX_GARMIN_ID else None


def schedule_id_of(payload: Any) -> Optional[int]:
    """The calendar entry id: `workoutScheduleId` in the schedule POST's answer, `scheduledWorkoutId` in a
    calendar entry of the GraphQL read (the same number; spike S0.2)."""
    if not isinstance(payload, dict):
        return None
    for name in ("workoutScheduleId", "scheduledWorkoutId"):
        n = _pos_int(payload.get(name))
        if n is not None:
            return n
    return None


# --- the executor --------------------------------------------------------------------------------------------


class ReadFailed(Exception):
    """A Garmin read before the writes failed; .group is tool_errors' group (or None)."""

    __module__ = "plan_writes"  # log lines name it module.Class (log_privacy): the same in every file of the package

    def __init__(self, reason: str, group: Optional[str]) -> None:
        super().__init__(reason)
        self.reason = reason
        self.group = group
