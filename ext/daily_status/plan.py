"""The training plan link (PLAN_TRACKING=on): today's plan session, the logged pain and the plan facts the cap
stage reads."""

from __future__ import annotations

import datetime as dt
import asyncio
import importlib
import sys
import threading
from typing import Any, Callable, Collection, Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple, TypeVar, cast
from zoneinfo import ZoneInfo

import red_flag_days
import status_common as sc

from daily_status.consts import (
    COPIES_WAIT_S,
    PAIN_FROM_PLAN,
    PLAN_TIMEOUT_S,
    SYMPTOM_NOTE_DAYS,
    log,
)
from daily_status.rules import (
    day_pain_out,
    pain_cap_out,
    recommend,
    recommendation_en,
    stronger_pain,
)


# --- training plan (PLAN_TRACKING=on) ------------------------------------------
#
# With the plan switch on, plan_tracking.configured_store() gives the plan store; the report then refreshes the
# plan's links from the day's activities and calendar and adds today's plan session ("plan") and, on each of
# today's calendar workouts that is the plan's own, today[i].plan. Best effort: a missing module, the switch
# off, no profile id, a database error or a lookup slower than PLAN_TIMEOUT_S leave the report as it is
# without the plan (switch off: byte for byte the answer without plans). The plan feeds no flag and not the
# level. It changes the recommendation in two cases: since RULES_VERSION 2 (1.2.0 app test 9a) the day's plan
# sessions not on the calendar count as planned workouts (plan_planned, recommendation_plan); since
# RULES_VERSION 3 (1.2.1) the pain cap: when the athlete logged pain of 4 or more, or sharp pain, with
# log_feedback for a plan session of yesterday or today (plan_tracking.recent_pain), the recommendation is
# capped (pain_capped) and the answer says why in "pain_cap". Since RULES_VERSION 4 (1.2.5) the cap also reads
# the pain logged by date for yesterday or today (log_feedback's date form, plan_tracking.recent_day_pain), with
# or without an active plan; of a plan session's and a date's record the stronger sets the one cap
# (stronger_pain). Without that feedback, and whenever the plan section is left out (the switch off, no account
# id, a lookup slower than PLAN_TIMEOUT_S), the pain cap leaves the recommendation as it is. Since RULES_VERSION 5
# (1.3.0) add_plan hands its pain and the plan's hard session back, and one cap stage (apply_caps, in
# finish_status) applies them with the morning check-in's caps, in both modes.

_T = TypeVar("_T")
_TODAY_PLAN_KEYS = (
    "workout_key",
    "date",
    "role",
    "sport",
    "planned_km",
    "planned_min",
    "link_status",
    "feedback_due",
    "feedback_for",
)
# v4: each session of `plans` (a day with more than one session: a swim and a run, a brick's ride and run).
_PLAN_SESSION_KEYS = ("workout_key", "role", "sport", "planned_km", "planned_min", "link_status")


# plan_context (1.2.4): the week of the plan, its phase and kind (plan_tracking.plan_context).
_CONTEXT_KEYS = ("week", "weeks", "phase", "week_kind")


def plan_tracking_store() -> Tuple[Any, Any]:
    """(plan_tracking module, its configured store), or (None, None) when the module is missing, the switch is
    off or anything fails. No database access."""
    try:
        module = importlib.import_module("plan_tracking")
        store = module.configured_store()
    except Exception as exc:  # noqa: BLE001 - no plan section, never a failed report
        if not isinstance(exc, ImportError):  # configured_store() never raises: anything here is a bug
            sc.log_soft_failure(log, "plans: the plan store is not available", exc)
        return None, None
    return (module, store) if store is not None else (None, None)


def profile_id(payloads: Mapping[str, Any]) -> Optional[str]:
    """The Garmin profile id from the day's answers (the account fingerprint of the plans and the history only;
    never in the answer, never stored). history_extract.profile_id is this function."""
    for value in (
        sc.dig(payloads.get("stats"), "userProfileId"),
        sc.dig(payloads.get("sleep"), "dailySleepDTO", "userProfilePK"),
        sc.dig(payloads.get("hrv"), "userProfilePk"),
    ):
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, (int, str)) and str(value).strip():
            return str(value).strip()
    return None


# plan_call's log lines (fixed texts) by lookup: when it raised, when it was slower than its limit.
_LOOKUP_LOGS = {
    "copies": (
        "workout copies: the planned workouts were not kept",
        "workout copies: keeping the planned workouts took longer than %ss; the report did not wait",
    ),
    "plan": (
        "plans: the plan lookup failed",
        "plans: the plan lookup took longer than %ss; the report has no plan section",
    ),
    "checkin": (
        "checkin: the check-in lookup failed",
        "checkin: the check-in lookup took longer than %ss; the report has no check-in",
    ),
    "earlier": (
        "checkin: the earlier check-ins lookup failed",
        "checkin: the earlier check-ins lookup took longer than %ss; no note from them and no rules v6 shadow",
    ),
}


async def plan_call(
    work: Callable[[], _T], timeout_s: float, what: str = "plan", expected: Tuple[type, ...] = ()
) -> Optional[_T]:
    """work() in a daemon thread, awaited at most timeout_s: its result, or None when it raised or was slower.

    A daemon thread, not the loop's executor: a stuck database call must hold up neither the answer nor the
    process shutdown. what ("plan", "checkin" or "earlier") picks the log lines and names the thread; an
    `expected` failure (the check-in store did not answer) is a warning, anything else an error
    (sc.log_soft_failure)."""
    failed, slow = _LOOKUP_LOGS[what]
    loop = asyncio.get_running_loop()
    done: "asyncio.Future[Optional[_T]]" = loop.create_future()

    def settle(value: Optional[_T]) -> None:
        if not done.done():
            done.set_result(value)

    def run() -> None:
        value: Optional[_T] = None
        try:
            value = work()
        except Exception as exc:  # noqa: BLE001 - no plan section, never a failed report
            # plan_tracking's readers answer around a database failure themselves: what reaches here is a bug
            sc.log_soft_failure(log, failed, exc, expected)
        try:
            loop.call_soon_threadsafe(settle, value)
        except RuntimeError:  # the loop has closed: nobody waits any more
            pass

    threading.Thread(target=run, name=f"{what}-status", daemon=True).start()
    try:
        return await asyncio.wait_for(done, timeout=max(0.0, timeout_s))
    except asyncio.TimeoutError:
        log.warning(slow, timeout_s)
        return None


async def keep_copies(
    entries: Optional[List[Dict[str, Any]]],
    curated_of: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]],
    payloads: Mapping[str, Any],
) -> None:
    """ANALYSIS_STORE=on: keep the server's copy of the planned workouts this report read (workout_copy_tools), for
    analyze_activity once Garmin drops them from the calendar. The report waits at most COPIES_WAIT_S and never
    shows a failure. Nothing without the signed-in profile's id."""
    module, profile = sys.modules.get("workout_copy_tools"), profile_id(payloads)
    items = [(entry, curated) for entry in entries or [] if (curated := curated_of(entry)) is not None]
    if module is None or not items or profile is None or not module.on():
        return
    await plan_call(lambda: module.keep(items, profile), COPIES_WAIT_S, what="copies")


def dict_items(value: Any) -> List[Dict[str, Any]]:
    """The dict items of a Garmin list answer (anything else: none)."""
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def today_plan_out(value: Any) -> Optional[Dict[str, Any]]:
    """plan_tracking.today_plan()'s answer with its documented keys only (None stays None)."""
    if not isinstance(value, dict):
        return None
    out = {key: value.get(key) for key in _TODAY_PLAN_KEYS}
    out["feedback_due"] = bool(out["feedback_due"])
    plans = [{key: p.get(key) for key in _PLAN_SESSION_KEYS} for p in value.get("plans") or [] if isinstance(p, dict)]
    if len(plans) > 1:  # v4: only on a day with more than one session (a run plan's answer is as before)
        out["plans"] = plans
    if isinstance(value.get("block_ends"), str):  # 1.2.2: a fitness plan's block that ends within 7 days
        out["block_ends"] = value["block_ends"]
    return out


def plan_activities(payloads: Mapping[str, Any], day: dt.date, zone: dt.tzinfo) -> List[Dict[str, Any]]:
    """Yesterday's and today's activity-list items for plan tracking, each dated as the rest of the report
    dates it (status_common.activity_times with the day the list was asked for): an item with no
    startTimeLocal gets that day as its startTimeLocal (with the GMT time read in zone when it falls on that
    day, else the date only), so the plan refresh never files it under another day."""
    out = []
    for name, asked in (("activities_prev", day - dt.timedelta(days=1)), ("activities_today", day)):
        for a in dict_items(payloads.get(name)):
            listed, start = sc.activity_times(a, zone, asked)
            if sc.activity_times(a, zone)[0] != listed:
                a = dict(a)
                a["startTimeLocal"] = (
                    start.strftime("%Y-%m-%d %H:%M:%S")
                    if start is not None and start.date() == asked
                    else asked.isoformat()
                )
            out.append(a)
    return out


def plan_context_out(value: Any) -> Optional[Dict[str, Any]]:
    """plan_tracking.plan_context()'s answer with its documented keys only (anything but a dict: None)."""
    if not isinstance(value, dict):
        return None
    out = {key: value.get(key) for key in _CONTEXT_KEYS}
    out["races"] = [
        {k: r[k] for k in ("race", "date", "kind", "days_to") if k in r}
        for r in value.get("races") or []
        if isinstance(r, dict)
    ]
    for key in ("block_end", "days_to_block_end"):
        if key in value:  # a fitness plan only
            out[key] = value[key]
    pain = value.get("last_pain")
    out["last_pain"] = (
        {k: pain.get(k) for k in ("date", "workout_key", "pain", "sharp", "progression_hold")}
        if isinstance(pain, dict)
        else None
    )
    return out


def _daily_plan_lookup(
    module: Any,
    store: Any,
    day: dt.date,
    zone: ZoneInfo,
    payloads: Dict[str, Any],
    scheduled: Optional[List[Dict[str, Any]]],
    today_ids: List[int],
    today: dt.date,
) -> Optional[
    Tuple[
        Optional[Dict[str, Any]],
        Dict[int, Dict[str, Any]],
        List[Dict[str, Any]],
        Optional[Dict[str, Any]],
        Optional[Dict[str, Any]],
        Optional[Tuple[str, ...]],
        Tuple[dt.date, ...],
    ]
]:
    pid = profile_id(payloads)
    account = module.account_fp(store, pid) if pid is not None else None
    if not account:
        return None
    activities = plan_activities(payloads, day, zone)
    # One read of the plan for the whole lookup: refresh_links hands its state to the readers.
    state = module.refresh_links(store, account, day, activities, scheduled, tz=zone, today=today)
    session = today_plan_out(module.today_plan(store, account, day, state=state))
    ours: Dict[int, Dict[str, Any]] = {}
    if today_ids:
        found = module.ours_by_garmin_id(store, account, today_ids, state=state)
        for workout_id, row in found.items() if isinstance(found, dict) else []:
            if isinstance(row, dict) and isinstance(workout_id, int):
                ours[workout_id] = {"workout_key": row.get("workout_key"), "role": row.get("role")}
    reader = getattr(module, "day_sessions", None)
    sessions = reader(store, account, day, state=state) if reader is not None else []
    from_plan = module.recent_pain(store, account, day, state=state)
    pain = pain_cap_out(from_plan)
    by_date = getattr(module, "recent_day_pain", None)  # rules v4: with or without a plan (state None)
    if by_date is not None:
        pain = stronger_pain(pain, day_pain_out(by_date(store, account, day, state=state)))
    where = getattr(module, "plan_context", None)
    context = plan_context_out(where(store, account, day, state=state)) if where is not None else None
    held = _red_flags(store, account, today, zone, from_plan, pain) if day == today else ()
    sharp = getattr(module, "sharp_pain_days", None) if day == today else None  # 1.4.6, for symptom_note only
    days = sharp(store, account, day - dt.timedelta(days=SYMPTOM_NOTE_DAYS), day, state=state) if sharp else ()
    return session, ours, [s for s in sessions or [] if isinstance(s, dict)], pain, context, held, tuple(days)


def _red_flags(
    store: Any, account: str, today: dt.date, zone: ZoneInfo, from_plan: Any, pain: Optional[Mapping[str, Any]]
) -> Optional[Tuple[str, ...]]:
    """The kinds of red flag logged today (None: the marks could not be read): the marks', and sharp pain when the
    stored pain behind the cap was itself logged today (no mark from before 1.4.5, or one that failed). A plan
    session's date does not say when it was logged; a record by date is never stored before its date."""
    held = red_flag_days.holds_for(store, account, today, log)
    if pain is None or pain.get("sharp") is not True:
        return held
    if pain.get("source") == PAIN_FROM_PLAN:
        logged = red_flag_days.logged_today(from_plan, today, zone)
    else:
        logged = str(pain.get("date")) == today.isoformat()
    return tuple({red_flag_days.KIND_PAIN: None, **dict.fromkeys(held or ())}) if logged else held


def plan_planned(
    sessions: Sequence[Mapping[str, Any]],
    ours: Mapping[int, Mapping[str, Any]],
    today_ids: Sequence[Optional[int]],
    done: Sequence[str],
) -> List[Dict[str, Any]]:
    """Daily status rules v2 (1.2.0 app test 9a): the day's plan sessions not on the Garmin calendar (no calendar
    workout of today is theirs: plan writes off, or not committed yet), as planned workouts for the
    recommendation: {class, completed, plan}. class hard_or_long as the plan marks the session (its long and
    quality roles), else easy; completed once tracking linked it (done or partly done)."""
    on_calendar = {str(row.get("workout_key")) for row in ours.values()}
    ids = {i for i in today_ids if i is not None}
    out = []
    for s in sessions:
        if str(s.get("workout_key")) in on_calendar or s.get("garmin_workout_id") in ids:
            continue
        out.append(
            {
                "class": "hard_or_long" if s.get("hard_or_long") else "easy",
                "completed": s.get("link_status") in done,
                "plan": s.get("workout_key"),
            }
        )
    return out


class PlanFacts(NamedTuple):
    """What add_plan hands the cap stage (apply_caps): the logged pain (plan feedback and feedback by date,
    merged), today's planned workouts as the recommendation read them (None: the calendar's), whether the plan's
    own hard or long session is still to do today, and the workout_key of today's session the weekly review's A8
    can ease (the A8 pointer; None on another day's report). races: the active plan's races from the report's
    date on (plan_context's, also on a day without a session), which only race_note reads. red_flag: on today's report the kinds of
    red flag logged today (_red_flags; None: not known), which the notes and apply_red_flag read. sharp_days: on
    today's report the dates of the last days log_feedback's sharp pain is for, which only symptom_note reads."""

    pain: Optional[Dict[str, Any]]
    planned: Optional[List[Dict[str, Any]]]
    hard_left: bool
    swap_key: Optional[str]
    races: Sequence[Mapping[str, Any]] = ()
    red_flag: Optional[Tuple[str, ...]] = ()
    sharp_days: Tuple[dt.date, ...] = ()


def plan_hard_key(
    sessions: Sequence[Mapping[str, Any]], first_roles: Collection[str], done: Collection[str]
) -> Optional[str]:
    """The workout_key of the plan's first quality session or long run of the day not yet done or partly done
    (hard_or_long as the plan marks it, or a role plan_tracking.FIRST_ROLES names), else None. The pain table's
    hard_left reads it."""
    for s in sessions:
        key = s.get("workout_key")
        hard = bool(s.get("hard_or_long")) or s.get("role") in first_roles
        if hard and key and s.get("link_status") not in done:
            return str(key)
    return None


# (sport, role) -> True when the weekly review's A8 can ease such a session today (plan_review.a8_swappable)
SwapCheck = Callable[[Optional[str], Optional[str]], bool]


def a8_swappable() -> Optional[SwapCheck]:
    """plan_review.a8_swappable, the one test the review's A8 uses too, or None when the module is missing."""
    try:
        return cast(SwapCheck, importlib.import_module("plan_review").a8_swappable)
    except ImportError:
        return None


def plan_swap_key(
    sessions: Sequence[Mapping[str, Any]], done: Collection[str], swappable: Optional[SwapCheck]
) -> Optional[str]:
    """The workout_key of the plan's first session of the day that A8 can ease (`swappable`: a run's quality
    session or long run, a ride's or a swim's quality session; never a race) and not yet done or partly done,
    else None. None without the test."""
    for s in sessions:
        key = s.get("workout_key")
        if swappable is None or not key or s.get("link_status") in done:
            continue
        if swappable(s.get("sport"), s.get("role")):
            return str(key)
    return None


async def add_plan(
    status: Dict[str, Any],
    day: dt.date,
    zone: ZoneInfo,
    payloads: Dict[str, Any],
    entries: Optional[List[Dict[str, Any]]],
    today_entries: Optional[List[Dict[str, Any]]],
    now: Optional[dt.datetime] = None,
) -> Optional[PlanFacts]:
    """Add "plan" and today[i].plan to a full daily status when the plan switch is on (see above); the pain and
    the plan's hard session go back to the cap stage (rules v5: apply_caps, run once in finish_status). None
    with the switch off; without an answer from the store facts that say so (red_flag None)."""
    module, store = plan_tracking_store()
    if store is None:
        return None
    ids = [sc.path_int_id(e.get("workoutId")) for e in today_entries or []]
    wanted = [i for i in ids if i is not None]
    today = sc.local_now(zone, now).date()
    found = await plan_call(
        lambda: _daily_plan_lookup(module, store, day, zone, payloads, entries, wanted, today), PLAN_TIMEOUT_S
    )
    if found is None:
        return PlanFacts(None, None, False, None, red_flag=None)  # not known
    session, ours, sessions, pain, context, held, sharp_days = found
    status["plan"] = session
    if session is not None and context is not None:
        # 1.2.4: where today sits in the plan, and whether the pain cap applies today; never read by the rules
        status["plan_context"] = {**context, "pain_cap": pain is not None}
    for workout, workout_id in zip(status.get("today") or [], ids):
        if workout_id is not None and workout_id in ours:
            workout["plan"] = ours[workout_id]
    today_list = status.get("today")
    done = tuple(getattr(module, "DONE", ())) + tuple(getattr(module, "PARTIAL", ()))
    extra = plan_planned(sessions, ours, ids, done)
    planned: Optional[List[Dict[str, Any]]] = None
    if extra and today_list is not None:
        # rules v2 (9a): the plan's sessions not on the calendar are today's planned workouts too, so a plan
        # without plan writes gets the advice for its hard day (before: no_planned_workout on an empty calendar)
        planned = list(today_list) + extra
        code = recommend(str(status.get("level")), list(status.get("flags") or []), planned)
        status["recommendation"] = code
        status["recommendation_en"] = recommendation_en(code, planned)
        status["recommendation_plan"] = [str(x["plan"]) for x in extra]
    # rules v3 to v5: the caps read the same planned workouts as the recommendation (calendar + plan_planned)
    hard = plan_hard_key(sessions, frozenset(getattr(module, "FIRST_ROLES", ())), done)
    # the A8 pointer: only a session the review's A8 can ease, and only on today's report (A8 acts on today only)
    swap = plan_swap_key(sessions, done, a8_swappable()) if day == today else None
    races = context["races"] if context is not None else ()
    return PlanFacts(pain, planned, hard is not None, swap, races, held, sharp_days)
