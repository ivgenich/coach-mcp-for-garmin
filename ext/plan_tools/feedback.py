"""log_feedback's arguments and values, and ActivityFeedback (its activity form, ACTIVITY_FEEDBACK=on)."""

from __future__ import annotations

import asyncio
import datetime as dt
import importlib
from typing import Any, Callable, Dict, Mapping, Optional, Tuple, Union

import activity_feedback as af
import daily_status as ds
import plan_store as ps
import red_flag_days as rfd
import status_common as sc
import tool_errors

from plan_tools.texts import (
    ACTIVITY_ALONE_DETAIL,
    ACTIVITY_CLEAR_DETAIL,
    ACTIVITY_DAYS_DETAIL,
    ACTIVITY_PAIN_DETAIL,
    ACTIVITY_SWIM_DETAIL,
    ACTIVITY_UNKNOWN_DETAIL,
    log,
    no_account_text,
    NOTE_ACTIVITY,
    NOTE_ACTIVITY_CLEARED,
    NOTE_ACTIVITY_HELD,
    NOTE_ACTIVITY_NOTHING,
    NOTE_KEEP_PAIN,
    NOTE_KEEP_PAIN_CHECKIN,
    TEXT_ACTIVITY_GARMIN,
    TEXT_ACTIVITY_INCOMPLETE,
    TEXT_DB,
)
from plan_tools.parse import _DATE_RE, BadInput
from plan_tools.answers import _store_error_text


Values = Tuple[Optional[int], Optional[int], Optional[str], Optional[bool]]


def feedback_args(
    workout_key: Any, rpe: Any, pain: Any, pain_location: Any, sharp: Any
) -> Tuple[str, Union[Values, BadInput]]:
    """(workout_key, values_or_flag()'s answer) from log_feedback's arguments, or BadInput."""
    key = str(workout_key or "").strip()
    if not ps.key_ok(key, retired=False):
        raise BadInput("workout_key is a session key from plan_get, for example 20261206-run")
    return key, values_or_flag(rpe, pain, pain_location, sharp)


def values_or_flag(rpe: Any, pain: Any, pain_location: Any, sharp: Any) -> Union[Values, BadInput]:
    """feedback_values(), and for a call that tells sharp pain the BadInput itself, not raised: the caller first finds
    the session or the date, then answers with refused_feedback, which marks the day (1.4.6)."""
    try:
        return feedback_values(rpe, pain, pain_location, sharp)
    except BadInput as exc:
        if sharp is not True:
            raise
        return exc


def feedback_values(rpe: Any, pain: Any, pain_location: Any, sharp: Any) -> Values:
    """(rpe, pain, pain_location, sharp) from log_feedback's arguments, each None when not given (an empty
    pain_location too), or BadInput. Whether they make a whole record with the stored ones is
    ps.merge_feedback's check."""
    if isinstance(rpe, BadInput):  # PlanService.refused_call: a value was refused already
        raise rpe
    if rpe is not None and (isinstance(rpe, bool) or not isinstance(rpe, int) or not 1 <= rpe <= 10):
        raise BadInput("rpe must be a whole number from 1 to 10")
    if pain is not None and (isinstance(pain, bool) or not isinstance(pain, int) or not 0 <= pain <= 10):
        raise BadInput("pain must be a whole number from 0 to 10")
    if sharp is not None and not isinstance(sharp, bool):
        raise BadInput("sharp must be true or false")
    location = str(pain_location or "").strip().lower() or None
    if location is not None and location not in ps.PAIN_LOCATIONS:
        raise BadInput("pain_location must be one of: " + ", ".join(ps.PAIN_LOCATIONS))
    if rpe is None and pain is None and location is None and sharp is None:
        raise BadInput("give rpe, pain, pain_location or sharp")
    return rpe, pain, location, sharp


LOCATION_DETAIL = "pain_location must be one of the listed places"
DATE_FORMAT_DETAIL = "date must be YYYY-MM-DD: yesterday or today in the server's time zone"
DATE_RANGE_DETAIL = "date must be yesterday or today in the server's time zone; an older session cannot be logged"
NO_SESSION_DETAIL = (
    "give workout_key (a plan session's key from plan_get) or date (YYYY-MM-DD, yesterday or today, for any other "
    "session)"
)


def refused_feedback(
    exc: Exception, store: Any, fp: str, day: Optional[dt.date], today: dt.date, pain: Any, sharp: Any
) -> str:
    """The answer to values that make no whole record (no effort on a first one) or that cannot be stored (BadInput:
    pain 11). Sharp pain told in them holds for today all the same (1.4.6): the day is marked, and the answer gives the
    doctor sentence and, when only a value is missing, the way to keep the pain."""
    if sharp is not True:
        return tool_errors.bad_input_text(str(exc))
    given = {"pain": pain, "sharp": sharp}
    kept = day is not None and rfd.hold_refused(store, fp, rfd.REFUSED_FEEDBACK, day, today, given, log)
    stored = rfd.NOT_STORED_HELD if kept else rfd.NOT_STORED
    if isinstance(exc, BadInput):
        # the list of places leaves no room in the detail (200 characters); the tool's description has it
        said = LOCATION_DETAIL if str(exc).startswith("pain_location") else str(exc)
        return tool_errors.bad_input_text(f"{said}; {stored}") + " " + ds.RED_FLAG_STORED
    try:
        now = importlib.import_module("checkin").enabled()
    except ImportError:  # the lab bundle has the plan files only
        now = False
    keep = NOTE_KEEP_PAIN_CHECKIN if now else NOTE_KEEP_PAIN
    return tool_errors.bad_input_text(f"{exc}; {stored}. {keep}") + " " + ds.RED_FLAG_STORED


def feedback_day(date: Any, today: dt.date) -> dt.date:
    """log_feedback's date: YYYY-MM-DD, yesterday or today (`today`: REPORT_TZ's), or BadInput."""
    if not isinstance(date, str) or _DATE_RE.fullmatch(date.strip()) is None:
        raise BadInput(DATE_FORMAT_DETAIL)
    try:
        day = dt.date.fromisoformat(date.strip())
    except ValueError:
        raise BadInput(DATE_FORMAT_DETAIL) from None
    if not today - dt.timedelta(days=1) <= day <= today:
        raise BadInput(DATE_RANGE_DETAIL)
    return day


def activity_args(
    activity_id: Any,
    rpe: Any,
    pain: Any,
    pain_location: Any,
    sharp: Any,
    workout_key: Any,
    plan_id: Any,
    date: Any,
    clear: Any,
    equipment: Any,
    lengths_override: Any,
) -> Tuple[int, Dict[str, Any], bool]:
    """log_feedback's activity form, checked before any read: (activity id, the values given, clear), or BadInput."""
    if not isinstance(clear, bool):
        raise BadInput("clear must be true or false")
    if str(workout_key or "").strip() or str(plan_id or "").strip() or (date is not None and date != ""):
        raise BadInput(ACTIVITY_ALONE_DETAIL)
    # pain 0 and sharp false say "no pain" (the date form's defaults, which its description names): ignored here,
    # never stored. Any other pain value is refused.
    no_pain = pain is None or (pain == 0 and not isinstance(pain, bool))
    if not no_pain or (pain_location is not None and pain_location != "") or sharp not in (None, False):
        raise BadInput(ACTIVITY_PAIN_DETAIL)
    try:
        aid = af.check_activity_id(activity_id)
        if clear:
            if rpe is not None or equipment is not None or lengths_override is not None:
                raise BadInput(ACTIVITY_CLEAR_DETAIL)
            return aid, {}, True
        return aid, af.given_values(rpe, equipment, lengths_override), False
    except af.ActivityFeedbackError as exc:
        raise BadInput(str(exc)) from None


class ActivityIncomplete(ValueError):
    """Garmin's summary did not name the activity's owner or its date: nothing proves the activity may be logged."""

    __module__ = "plan_tools"  # log lines name it module.Class (log_privacy): the same in every file of the package


def activity_facts(raw: Any, today: dt.date) -> Dict[str, Any]:
    """Garmin's facts of the activity (af.summary_facts). No local date from Garmin is ActivityIncomplete (the
    7-day window cannot be checked); a day outside the last af.LOG_DAYS days is BadInput."""
    facts = af.summary_facts(raw)
    if facts["day"] is None:
        raise ActivityIncomplete("activity feedback: no date")
    if not today - dt.timedelta(days=af.LOG_DAYS - 1) <= facts["day"] <= today:
        raise BadInput(ACTIVITY_DAYS_DETAIL)
    return facts


def activity_answer(created: bool, row: Mapping[str, Any]) -> Dict[str, Any]:
    """log_feedback's activity answer: the record now stored (af.record), read_back_en and the note."""
    out: Dict[str, Any] = {"stored": True, "updated": not created}
    out.update(af.record(row))
    out.pop("logged_at", None)
    out["read_back_en"] = af.read_back_en(row)
    out["note"] = NOTE_ACTIVITY
    return out


class ActivityFeedback:
    """log_feedback's activity form (1.4.0, ACTIVITY_FEEDBACK=on): one Garmin read (the activity's summary, under
    the tool's call guard), then the plan store. Nothing here reads or changes a plan, feedback by date or
    get_daily_status."""

    def __init__(
        self,
        get_client: Callable[[], Any],
        store: Callable[[], ps.PlanStore],
        today: Callable[[], dt.date],
        guard: Optional[Callable[[], Any]] = None,
    ) -> None:
        self._client = get_client
        self._store = store
        self._today = today
        self._guard = guard  # launch.py's call guard; launch skips log_feedback (NO_GARMIN_TOOLS), so it is used here

    def _account(self) -> Tuple[Optional[ps.PlanStore], Optional[str], Optional[str]]:
        """(store, account fingerprint, a failure text): the account the history index recorded, as the date form."""
        store = None
        try:
            store = self._store()
            fp = store.history_account()
        except (ps.StoreError, ValueError) as exc:
            log.warning("plans: log_feedback failed (%s)", type(exc).__name__)
            return store, None, _store_error_text(store) if store is not None else TEXT_DB
        return store, fp, (no_account_text(store) if fp is None else None)

    def _clear(self, store: ps.PlanStore, fp: str, aid: int) -> str:
        try:
            removed = store.clear_activity_feedback(fp, aid)
        except (ps.StoreError, ValueError) as exc:
            log.warning("plans: log_feedback failed (%s)", type(exc).__name__)
            return _store_error_text(store)
        if removed:  # stored analyses may copy the cleared lengths and equipment
            import analysis_tools  # here, not at the top: the lab bundle imports this module with the plan files only

            analysis_tools.forget_activity(fp, aid)
        note = NOTE_ACTIVITY_CLEARED if removed else NOTE_ACTIVITY_NOTHING
        return sc.compact_json({"cleared": removed, "activity_id": aid, "note": note})

    def _guard_before(self) -> Tuple[Any, Optional[str]]:
        """(the guard to tell the outcome, None) or (None, the rate-limit text): refused during a cooldown, before
        any Garmin call. A guard that breaks is left out, as launch.py does: it never breaks a call."""
        guard = self._guard() if self._guard is not None else None
        if guard is None:
            return None, None
        import garmin_guard  # here, not at the top: the lab bundle imports this module with the plan files only

        try:
            guard.before_call(garmin_guard.TOOL)
        except garmin_guard.GuardBlocked:
            return None, tool_errors.client_text(tool_errors.RATE_LIMITED)
        except Exception:  # noqa: BLE001 - the guard never breaks a call
            return None, None
        guard.live_call_started()
        return guard, None

    async def _summary(self, aid: int) -> Tuple[Any, Optional[str]]:
        """(get_activity's answer, None) or (None, the answer to give: a failure or an unknown id). One guarded
        Garmin call; the client's method is looked up in the worker thread (sc.client_method)."""
        guard, blocked = self._guard_before()
        if blocked is not None:
            return None, blocked
        group: Optional[str] = tool_errors.INTERNAL
        try:
            client = self._client()
            results = await sc.fetch_all(
                {"activity": sc.call(sc.client_method(client, "get_activity"), aid)}, first="activity"
            )
            result = results.get("activity") or {}
            group = None if result.get("ok") else result.get("group") or tool_errors.UNAVAILABLE
        finally:
            if guard is not None:
                import garmin_guard  # as in _guard_before

                guard.live_call_finished()
                guard.after_outcome(garmin_guard.TOOL, group)
        reason = sc.systemic_failure(results, "activity")
        if reason:
            return None, f"Error: {reason}"
        if result.get("ok") and isinstance(sc.data_of(result), dict):
            return sc.data_of(result), None
        if result.get("group") in (tool_errors.NO_DATA, tool_errors.BAD_INPUT) or result.get("ok"):
            return None, tool_errors.bad_input_text(ACTIVITY_UNKNOWN_DETAIL)
        return None, TEXT_ACTIVITY_GARMIN

    def _save(self, store: ps.PlanStore, fp: str, aid: int, raw: Any, given: Dict[str, Any]) -> str:
        try:
            owner = af.owner_profile(raw)
            if owner is None:  # fail closed: an activity Garmin names no owner for is not shown to be this account's
                raise ActivityIncomplete("activity feedback: no owner")
            today = self._today()
            facts = activity_facts(raw, today)
            if store.account_fp(owner) != fp:
                raise BadInput(ACTIVITY_UNKNOWN_DETAIL)
            if ("equipment" in given or "lengths_override" in given) and facts["sport"] != "swim":
                raise BadInput(ACTIVITY_SWIM_DETAIL)
            af.merge(store.activity_feedback(fp, aid), given)  # a first record needs rpe: refused before the write
            created, row = store.save_activity_feedback(fp, aid, facts, **given)
        except BadInput as exc:
            return tool_errors.bad_input_text(str(exc))
        except ActivityIncomplete:
            return TEXT_ACTIVITY_INCOMPLETE
        except af.ActivityFeedbackError as exc:
            return tool_errors.bad_input_text(str(exc))
        except (ps.StoreError, ValueError) as exc:
            log.warning("plans: log_feedback failed (%s)", type(exc).__name__)
            return _store_error_text(store)
        answer = activity_answer(created, row)
        held = rfd.holds_for(store, fp, today, log)  # a red flag logged today
        if held:
            answer["note"] += " " + NOTE_ACTIVITY_HELD[held]
        return sc.compact_json(answer)

    async def log(self, activity_id: Any, **args: Any) -> str:
        try:
            aid, given, clear = activity_args(activity_id, **args)
        except BadInput as exc:
            return tool_errors.bad_input_text(str(exc))
        store, fp, failed = await asyncio.to_thread(self._account)
        if failed is not None or store is None or fp is None:
            return failed or TEXT_DB
        if clear:
            return await asyncio.to_thread(self._clear, store, fp, aid)
        raw, failed = await self._summary(aid)
        if failed is not None:
            return failed
        return await asyncio.to_thread(self._save, store, fp, aid, raw, given)
