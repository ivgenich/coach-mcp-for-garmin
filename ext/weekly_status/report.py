"""The report: the week's end and sources, the plan counts, feedback and check-ins from the stores,
build_weekly_status, the tool's registration and the build-time self-check."""

from __future__ import annotations

import asyncio
import datetime as dt
import importlib
import struct
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import daily_status as ds
import garmin_lists as gl
import mcp2_compat
import status_common as sc
import text_hygiene as th

from weekly_status.base import (
    ACTIVITY_LIMIT,
    CALL_TIMEOUT_S,
    CHECKIN_LEGS,
    CHECKIN_SYMPTOMS,
    HRV_WEEKS,
    IN_PROGRESS_EN,
    LEVEL_EN,
    PLAN_TIMEOUT_S,
    RULES_VERSION,
    THRESHOLDS,
    _PLAN_COUNT_KEYS,
    _iso_day,
    _left,
    _mask_keys,
)
from weekly_status.parse import (
    gear_odd,
    hrv_odd,
    parse_activities,
    parse_hrv,
    parse_schedule,
    parse_sleep,
    parse_training_status,
    parse_weigh_ins,
    sleep_odd,
    weigh_ins_odd,
)
from weekly_status.sections import (
    body_section,
    compute_level,
    evaluate_flags,
    fitness_section,
    gear_section,
    hrv_section,
    load_section,
    long_session_section,
    pick_long_session,
    plan_section,
    sleep_section,
    volume_gaps,
    volume_section,
)
from weekly_status.fetch import (
    _decoupling_chain,
    _gear_chain,
    _round1_calls,
    key_mode_round1_skips,
)
from weekly_status.text import (
    render_text,
)


# --- the report ---------------------------------------------------------------


def _end_date(value: Any, current: dt.datetime) -> dt.date:
    if value is None or not str(value).strip():
        return current.date() - dt.timedelta(days=1)
    day = sc.strict_date(str(value).strip())
    if day is None:
        raise sc.BadArgument(f"end_date must be YYYY-MM-DD, got {value!r}")
    return sc.report_date(day, "end_date", value)  # BadArgument outside 0002-01-01..9998-12-31


def week_in_progress(start: dt.date, end: dt.date, today: dt.date) -> Optional[Dict[str, Any]]:
    """The "week_in_progress" mark of a week whose last day is today or later, else None: days, days_elapsed (its
    days that are over, today not counted; 0 for a week still ahead) and a fixed sentence. It feeds no flag and no
    level, and no number changes."""
    if end < today:
        return None
    return {"days": (end - start).days + 1, "days_elapsed": max(0, (today - start).days), "note_en": IN_PROGRESS_EN}


def _activities_cut(raw: Any) -> bool:
    """True when the activity search answer fills its one page (ACTIVITY_LIMIT items or more): Garmin may have
    cut activities of the 14 days, so the volume comparison is not complete."""
    if isinstance(raw, dict):
        raw = raw.get("activityList") or raw.get("activities") or []
    return isinstance(raw, list) and len(raw) >= ACTIVITY_LIMIT


def _missing(
    status: Dict[str, Any], *, volume_ok: bool, plan_ok: bool, gear_ok: bool, gear_complete: bool
) -> List[str]:
    out: List[str] = []
    hrv = status["hrv"]
    out += [f"hrv.{k}" for k in ("avg_7d", "avg_28d", "status", "balanced_low", "balanced_upper") if hrv[k] is None]
    sleep = status["sleep"]
    if not sleep["nights"]:
        out.append("sleep")
    elif sleep["avg_score"] is None:
        out.append("sleep.avg_score")
    if not volume_ok:
        out.append("volume")
    out += volume_gaps(status["volume"])
    load = status["load"]
    out += [
        f"load.{k}"
        for k in ("acute", "chronic", "acwr", "acwr_status", "chronic_7d_ago", "optimal_min", "optimal_max")
        if load[k] is None
    ]
    if not plan_ok:
        out.append("plan")
    elif status["plan"]["completed"] is None:
        out += ["plan.completed", "plan.on_planned_day", "plan.moved", "plan.completion_pct"]
    long_session = status["long_session"]
    if long_session is None:
        out.append("long_session")
    elif long_session["decoupling_pct"] is None:
        out.append("long_session.decoupling_pct")
    fitness = status["fitness"]
    out += [
        f"fitness.{k}"
        for k in ("vo2max_run", "vo2max_bike", "training_status", "training_balance")
        if fitness[k] is None
    ]
    body = status["body"]
    if body["weight_kg"] is None:
        out.append("body.weight_kg")
    elif body["weight_change_kg"] is None:
        out.append("body.weight_change_kg")
    if not gear_ok:
        out.append("gear")
    elif not gear_complete:
        out.append("gear.km")
    return out


def _odd_sources(
    data: Mapping[str, Any], results: Mapping[str, Dict[str, Any]], start: dt.date, end: dt.date
) -> List[str]:
    """ "missing" paths for the parts whose Garmin answer held a value that could not be read, so the numbers shown
    are without it: hrv.<date>, sleep.<date>, body.weigh_ins, gear. One log line names them (never a value)."""
    out: List[str] = []
    for back in sorted(HRV_WEEKS, reverse=True):
        day = (end - dt.timedelta(days=back)).isoformat()
        out += [f"hrv.{day}"] if hrv_odd(data.get(f"hrv@{day}")) else []
    for offset in range(7):
        day = (start + dt.timedelta(days=offset)).isoformat()
        out += [f"sleep.{day}"] if sleep_odd(data.get(f"sleep@{day}")) else []
    out += ["body.weigh_ins"] if weigh_ins_odd(data.get("weigh_ins")) else []
    out += ["gear"] if gear_odd(sc.data_of(results.get("gear"))) else []
    if out:
        ds.log.warning("weekly status: a value of an unexpected type was left out: %s", ", ".join(out))
    return out


def week_profile_id(data: Mapping[str, Any], start: dt.date, end: dt.date) -> Optional[str]:
    """The Garmin profile id (the plan account fingerprint only): from the week's HRV or sleep answers, else
    the last used device's userProfileNumber, else an activity's ownerId."""
    days = [end - dt.timedelta(days=back) for back in HRV_WEEKS]
    days += [start + dt.timedelta(days=offset) for offset in range(7)]
    for day in days:
        for name in (f"hrv@{day.isoformat()}", f"sleep@{day.isoformat()}"):
            payload = data.get(name)
            pid = ds.profile_id({"hrv": payload} if name.startswith("hrv@") else {"sleep": payload})
            if pid is not None:
                return pid
    number = sc.path_int_id(sc.dig(data.get("device_last_used"), "userProfileNumber"))
    if number is not None:
        return str(number)
    for activity in _activity_items(data.get("activities")):
        owner = sc.path_int_id(activity.get("ownerId"))
        if owner is not None:
            return str(owner)
    return None


def _activity_items(raw: Any) -> List[Dict[str, Any]]:
    """The activity search answer's items (a list, or Garmin's activityList wrapper)."""
    if isinstance(raw, dict):
        raw = raw.get("activityList") or raw.get("activities") or []
    return [a for a in raw if isinstance(a, dict)] if isinstance(raw, list) else []


def plan_counts_out(value: Any) -> Optional[Dict[str, Any]]:
    """plan_tracking.week_counts()'s answer with its documented keys only (None stays None)."""
    if not isinstance(value, dict):
        return None
    out: Dict[str, Any] = {key: value.get(key) for key in _PLAN_COUNT_KEYS}
    by_sport = value.get("by_sport")
    if isinstance(by_sport, dict) and by_sport:  # v4: a multisport plan only (a single-sport plan's is as before)
        out["by_sport"] = {
            str(sport): {key: counts.get(key) for key in _PLAN_COUNT_KEYS}
            for sport, counts in by_sport.items()
            if isinstance(counts, dict)
        }
    if isinstance(value.get("block_ends"), str):  # 1.2.2: a fitness plan's block that ends within 7 days
        out["block_ends"] = value["block_ends"]
    return out


async def plan_counts(
    data: Mapping[str, Any],
    start: dt.date,
    end: dt.date,
    zone: Any = None,
    today: Optional[dt.date] = None,
    *,
    activities_ok: bool = True,
) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """(found, the training plan's counts of the week start..end) with PLAN_TRACKING=on; (False, None) when the
    switch is off, the module is missing, there is no profile id, or the lookup failed or was slower than
    PLAN_TIMEOUT_S (daily_status.plan_call). First the plan's links are refreshed from the 14 days of
    activities (end - 13 .. end) and the week's calendar, so a session whose window the daily reports never
    covered whole is settled here; then the week is counted from that one read of the plan. When the activity
    search failed (activities_ok false) nothing is settled from it, and when its one page is full
    (_activities_cut) nothing is settled from the days the page may lack. Never raises; the counts feed no
    flag and no level."""
    module, store = ds.plan_tracking_store()
    if store is None:
        return False, None
    pid = week_profile_id(data, start, end)
    if pid is None:
        return False, None

    def lookup() -> Optional[Tuple[Optional[Dict[str, Any]]]]:
        account = module.account_fp(store, pid)
        if not account:
            return None
        raw = data.get("activities")
        state = module.refresh_links(
            store,
            account,
            end,
            _activity_items(raw) if activities_ok else None,
            ds.schedule_entries(data.get("schedule")),
            first=end - dt.timedelta(days=13),
            last=end,
            tz=zone,
            today=today,
            cut=activities_ok and _activities_cut(raw),
        )
        return (plan_counts_out(module.week_counts(store, account, start, state=state)),)

    found = await ds.plan_call(lookup, PLAN_TIMEOUT_S)
    return (True, found[0]) if found is not None else (False, None)


async def feedback_by_date(data: Mapping[str, Any], start: dt.date, end: dt.date) -> Optional[Dict[str, Any]]:
    """The effort and pain logged by date in the week start..end (plan_tracking.week_feedback_by_date: log_feedback's
    date form, 1.2.5) with PLAN_TRACKING=on; None when the switch is off, there is no profile id, nothing was
    logged, or the lookup failed or was slower than PLAN_TIMEOUT_S. No plan is needed. Never raises; it feeds
    no flag and no level."""
    module, store = ds.plan_tracking_store()
    if store is None or not hasattr(module, "week_feedback_by_date"):
        return None
    pid = week_profile_id(data, start, end)
    if pid is None:
        return None

    def lookup() -> Tuple[Optional[Dict[str, Any]]]:
        return (module.week_feedback_by_date(store, module.account_fp(store, pid), start),)

    found = await ds.plan_call(lookup, PLAN_TIMEOUT_S)
    return found[0] if found is not None else None


def checkins_section(
    records: Any, start: dt.date, end: dt.date, caps_of: Callable[[Mapping[str, Any]], List[str]]
) -> Dict[str, Any]:
    """The "checkins" block of the week start..end from the stored records (checkin.checkins_between): the days
    with a check-in of the days in the week, each day's fields as stored (daily_status.checkin_out: anything
    else reads as not answered) with the caps it sets under daily rules v5 (caps_of: checkin.record_caps, the
    caps log_checkin lists: record_caps, what the record sets, not what changed that day's advice), the days with
    such a cap (record_cap_days), and the days per symptom group and per legs answer (a field
    not answered is not counted). One record per date, the first one given."""
    days: Dict[dt.date, Dict[str, Any]] = {}
    for value in records if isinstance(records, list) else []:
        day = _iso_day(value.get("date", value.get("day"))) if isinstance(value, Mapping) else None
        record = ds.checkin_out(value)
        if day is None or record is None or not start <= day <= end or day in days:
            continue
        days[day] = {"date": day.isoformat(), **record, "record_caps": list(caps_of(record))}
    by_day = [days[d] for d in sorted(days)]
    return {
        "days": (end - start).days + 1,
        "checked_in": len(by_day),
        "by_day": by_day,
        "record_cap_days": sum(1 for d in by_day if d["record_caps"]),
        "symptoms": {g: sum(1 for d in by_day if d["symptoms"] == g) for g in CHECKIN_SYMPTOMS},
        "legs": {g: sum(1 for d in by_day if d["legs"] == g) for g in CHECKIN_LEGS},
    }


async def checkins_week(data: Mapping[str, Any], start: dt.date, end: dt.date) -> Optional[Dict[str, Any]]:
    """The week's "checkins" block (checkins_section) with the check-in on, read within PLAN_TIMEOUT_S in a
    daemon thread (daily_status.plan_call, as the daily status reads its check-in); None when the switch is off,
    the module is missing, or the read failed or was slower. The account hint is week_profile_id's (checkin.py
    binds the account itself). Never raises; it feeds no flag and no level."""
    try:
        module = importlib.import_module("checkin")
    except ImportError:
        return None
    try:
        on = bool(module.enabled())
        read, caps_of = module.checkins_between, module.record_caps
    except Exception as exc:  # noqa: BLE001 - no check-in block, never a failed report
        sc.log_soft_failure(ds.log, "checkin: the check-in reader is not available", exc)
        return None
    if not on:
        return None
    hint = week_profile_id(data, start, end)

    def lookup() -> Tuple[Any]:
        return (read(hint, start, end),)

    found = await ds.plan_call(lookup, PLAN_TIMEOUT_S, what="checkin", expected=ds.checkin_expected())
    if found is None or found[0] is None:
        return None
    return checkins_section(found[0], start, end, caps_of)


def _with_checkins(status: Dict[str, Any], block: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """status with "checkins" right after "sleep" (None: status as it was)."""
    if block is None:
        return status
    items = list(status.items())
    at = [k for k, _ in items].index("sleep") + 1
    return dict(items[:at] + [("checkins", block)] + items[at:])


async def _with_plan_sections(
    status: Dict[str, Any],
    data: Mapping[str, Any],
    start: dt.date,
    end: dt.date,
    zone: Any,
    today: dt.date,
    activities_ok: bool,
) -> Dict[str, Any]:
    """status with training_plan (plan_counts) and feedback_by_date right after the calendar's "plan" section,
    each when it has an answer; feedback_by_date only after a plan lookup that answered (the switch on, a
    profile id, the store in time)."""
    found, counts = await plan_counts(data, start, end, zone, today, activities_ok=activities_ok)
    by_date = await feedback_by_date(data, start, end) if found else None
    added = ([("training_plan", counts)] if found else []) + ([("feedback_by_date", by_date)] if by_date else [])
    if not added:
        return status
    items = list(status.items())
    at = [k for k, _ in items].index("plan") + 1
    return dict(items[:at] + added + items[at:])


async def _with_store_sections(
    status: Dict[str, Any],
    data: Mapping[str, Any],
    start: dt.date,
    end: dt.date,
    zone: Any,
    today: dt.date,
    activities_ok: bool,
    key_mode: bool,
) -> Dict[str, Any]:
    """status with what the server's own database adds, read side by side: the plan sections (_with_plan_sections,
    full mode only) and the week's check-ins (checkins_week, both modes)."""
    checkins = checkins_week(data, start, end)
    if key_mode:
        return _with_checkins(status, await checkins)
    plans = _with_plan_sections(status, data, start, end, zone, today, activities_ok)
    status, block = await asyncio.gather(plans, checkins)
    return _with_checkins(status, block)


async def build_weekly_status(
    client: Any,
    end_date: str = "",
    *,
    tz: Optional[str] = None,
    include_sources: bool = False,
    text_format: str = "",
    now: Optional[dt.datetime] = None,
    key_mode: bool = False,
) -> Dict[str, Any]:
    """The weekly status dict.

    Raises BadArgument (a ValueError) for a malformed end_date, an unknown
    text_format, an unknown time zone or (tz not given) an unset REPORT_TZ,
    and SystemicFailure when the first call fails systemically (login, rate
    limit, network, stall; no other call was made). Any other Garmin failure
    ends up in "missing" / "sources" instead.

    key_mode (GARMIN_AUTH=key): the sources of key_mode_round1_skips(), gear
    and the details chart are never called, activities runs first, and the
    answer carries "key_mode_note" (also the last line of the markdown text).
    """
    text_format = sc.text_format(text_format)
    zone = sc.zone(tz)
    current = sc.local_now(zone, now)
    end = _end_date(end_date, current)
    start = end - dt.timedelta(days=6)
    started = time.monotonic()

    first = "activities" if key_mode else "device_last_used"
    results = await sc.fetch_all(
        _round1_calls(client, start, end),
        first=first,
        timeout_s=CALL_TIMEOUT_S,
        deadline_s=_left(started),
        skip=key_mode_round1_skips(end) if key_mode else frozenset(),
    )
    failed = sc.systemic_failure(results, first)
    if failed:
        raise sc.SystemicFailure(failed)
    data = {name: sc.data_of(res) for name, res in results.items()}
    slim: Dict[str, Any] = {}

    # First round -> parsed inputs.
    hrv_weeks = []
    for back in HRV_WEEKS:
        name = f"hrv@{(end - dt.timedelta(days=back)).isoformat()}"
        hrv_weeks.append(parse_hrv(data.get(name)))
        slim[name] = hrv_weeks[-1]
    nights = []
    for offset in range(7):
        day = start + dt.timedelta(days=offset)
        nights.append(parse_sleep(data.get(f"sleep@{day.isoformat()}"), day))
        slim[f"sleep@{day.isoformat()}"] = nights[-1] or {"synced": False}
    # An activity that cannot be put on its day or under its sport makes every count too low: no volume then.
    volume_ok = bool(results["activities"].get("ok")) and gl.readable_activities(data["activities"], zone, ds.log)
    acts = parse_activities(data["activities"], zone) if volume_ok else None
    # One page of ACTIVITY_LIMIT, no second request: a full page may lack activities of the 14 days, so the
    # comparison with the week before is not trusted (change_pct null, no volume_jump, "volume" in missing).
    volume_cut = volume_ok and _activities_cut(data["activities"])
    slim["activities"] = {"count": len(acts or []), "types": sorted({str(a["type"]) for a in acts or []})}
    devices = data.get("devices")
    slim["devices"] = {"count": len(devices) if isinstance(devices, list) else None}
    ts_now = parse_training_status(data.get(f"training_status@{end.isoformat()}"), devices)
    week_ago = (end - dt.timedelta(days=7)).isoformat()
    ts_week_ago = parse_training_status(data.get(f"training_status@{week_ago}"), devices)
    slim[f"training_status@{end.isoformat()}"] = ts_now
    slim[f"training_status@{week_ago}"] = ts_week_ago
    schedule = parse_schedule(data.get("schedule"), start, end) if results["schedule"].get("ok") else None
    slim["schedule"] = {
        "in_week": len(schedule) if schedule is not None else None,
        "linked": sum(1 for s in schedule or [] if s["activity_id"] is not None),
    }
    weighs = parse_weigh_ins(data.get("weigh_ins")) if results["weigh_ins"].get("ok") else None
    slim["weigh_ins"] = {"count": len(weighs) if weighs is not None else None}
    # It goes into get_gear's URL (?userProfilePk=...): anything but a positive integer counts as no number.
    profile_number = sc.path_int_id(sc.dig(data.get("device_last_used"), "userProfileNumber"))
    slim["device_last_used"] = {"profile_number": profile_number is not None}

    # Second round: gear and decoupling chains side by side. (A systemic
    # first failure has raised above, before any other call.)
    long_act = pick_long_session(acts, start, end)
    (gear_results, gear_slims, gear_items), (drift_results, drift_slims, drift) = await asyncio.gather(
        _gear_chain(client, profile_number, started, key_mode), _decoupling_chain(client, long_act, started, key_mode)
    )
    results.update(gear_results)
    results.update(drift_results)
    slim.update(gear_slims)
    slim.update(drift_slims)

    in_progress = week_in_progress(start, end, current.date())
    gear, gear_complete = gear_section(gear_items) if gear_items is not None else ([], True)
    status: Dict[str, Any] = {
        "kind": "weekly_status",
        "rules_version": RULES_VERSION,
        "start": start.isoformat(),
        "end": end.isoformat(),
        **({"week_in_progress": in_progress} if in_progress else {}),
        "generated_at": current.replace(microsecond=0).isoformat(),
        "tz": str(zone.key),
        "level": None,
        "level_en": None,
        "hrv": hrv_section(hrv_weeks),
        "sleep": sleep_section(nights),
        "volume": volume_section(acts, start, end),
        "load": load_section(ts_now, ts_week_ago),
        "plan": plan_section(schedule, acts, start, end, current.date()),
        "long_session": long_session_section(long_act, drift),
        "fitness": fitness_section(ts_now),
        "body": body_section(weighs, start, end),
        "gear": gear,
    }
    status = await _with_store_sections(status, data, start, end, zone, current.date(), volume_ok, key_mode)
    if volume_cut:
        status["volume"]["change_pct"] = None
    flags = evaluate_flags(status)
    if volume_cut:
        flags = [f for f in flags if f["id"] != "volume_jump"]
    level = compute_level(
        flags,
        hrv_missing=status["hrv"]["avg_7d"] is None,
        sleep_missing=not status["sleep"]["nights"],
        volume_missing=not volume_ok or volume_cut or status["volume"]["total_hours"] is None,
    )
    status["level"] = level
    status["level_en"] = LEVEL_EN[level]
    status["flags"] = flags
    status["missing"] = _missing(
        status,
        volume_ok=volume_ok and not volume_cut,
        plan_ok=schedule is not None,
        gear_ok=gear_items is not None,
        gear_complete=gear_complete,
    )
    status["missing"] += [path for path in _odd_sources(data, results, start, end) if path not in status["missing"]]
    if any(start <= a["date"] <= end and sc.is_multisport_type(a["type"]) for a in acts or []):
        status["multisport_note"] = sc.MULTISPORT_NOTE_EN
    status["thresholds"] = {k: (list(v) if isinstance(v, list) else v) for k, v in THRESHOLDS.items()}
    # Each error is a fixed phrase from status_common (never Garmin's text), so it holds no identifier.
    status["sources"] = sc.source_meta(results)
    if key_mode:
        status["key_mode_note"] = sc.KEY_MODE_NOTE
    if include_sources:
        # Slims hold Garmin codes (activity types, training-status phrases) and the key paths Garmin's key
        # names; our answers skip the tool-call wrapper's cleaning, so the subtree is cleaned here.
        status["debug"] = th.clean_json(
            {
                name: {"slim": slim.get(name), "keys": sc.key_paths(_mask_keys(sc.data_of(res)))}
                for name, res in results.items()
                if res.get("ok")
            }
        )[0]
    if text_format:
        # No catch: a rendering bug reaches launch.py's tool-error wrapper, which logs its traceback.
        status["text"] = render_text(status, text_format)
    return status


# --- MCP tool -----------------------------------------------------------------


def register_tools(app: Any, get_client: Callable[[], Any], key_mode: bool = False) -> Any:
    """Register get_weekly_status on upstream's (filtered) app.

    get_client returns upstream's configured Garmin client at call time.
    key_mode (GARMIN_AUTH=key) is passed to build_weekly_status.
    """

    # server_loop: off mcp2_compat's shared tool loop, which upstream's async tools block for each Garmin
    # call; there that time would count against fetch_all's per-call timeout and the report deadline. Every
    # Garmin call here is awaited in a worker thread, so the server's loop stays free.
    @app.tool()
    @mcp2_compat.server_loop
    async def get_weekly_status(end_date: str = "", include_sources: bool = False, text_format: str = "") -> str:
        """Weekly training review: the 7 days ending end_date vs the 7 days before.

        Covers HRV (7-day vs 28-day average, Garmin status and baseline), sleep
        (average, nights under 6 h, score), volume per sport (sessions, km,
        hours), Garmin training load (acute, chronic and its change over the
        week, ACWR), scheduled workouts done this week (completed = due
        workouts linked by Garmin or done by an activity of the same sport
        from 1 day before to 2 days after the planned day; on_planned_day =
        done on the planned day; done_early = workouts still ahead Garmin
        already linked; linked = Garmin's own count), the
        week's longest ride or run of 60+ min with its heart-rate decoupling,
        VO2max and training status, weight, and shoes/bikes near their
        distance limit. Returns JSON with flags and a level
        (green/yellow/red/incomplete).

        Every number, flag and the level are computed on the server by fixed
        rules (thresholds are in the result). Report them as given; do not
        recompute or change them and do not add thresholds of your own. null
        means no value (listed in "missing"). decoupling_pct: negative = heart
        rate rose relative to power/speed in the second half (drift); within
        +-5% is stable; positive = output rose relative to heart rate.
        "checkins" (when present): the week's morning check-ins as stored;
        record_caps are the caps a record sets, not proof a session changed.
        "week_in_progress" (when present): the week is not over; say so with
        its totals and changes.

        Args:
            end_date: Last day of the week, YYYY-MM-DD. Empty = yesterday.
            include_sources: Add raw-source debug details (for automation and
                debugging).
            text_format: "markdown" adds a ready English report in "text"
                (for automation); empty = JSON only.
        """
        try:
            text_format = sc.text_format(text_format)
        except sc.BadArgument:
            return "Error: text_format must be '' or 'markdown'."
        # Only a bad argument and a failed first call answer as text here. Anything else is a bug: it
        # propagates to launch.py's tool-error wrapper, which logs the traceback under a ref and gives the
        # client a fixed text.
        try:
            status = await build_weekly_status(
                get_client(),
                end_date,
                include_sources=include_sources,
                text_format=text_format,
                key_mode=key_mode,
            )
        except (sc.BadArgument, sc.SystemicFailure) as exc:
            return f"Error: {exc}"
        return sc.compact_json(status)

    return app


# Garmin client methods this module calls (checked by selfcheck at build time).
_CLIENT_METHODS = (
    "connectapi",
    "get_device_last_used",
    "get_devices",
    "get_hrv_data",
    "get_sleep_data",
    "get_training_status",
    "query_garmin_graphql",
    "get_weigh_ins",
    "get_gear",
    "get_gear_stats",
    "download_activity",
    "get_activity_details",
)


def _drift_probe() -> bytes:
    """A small FIT file: 80 minutes of records 10 s apart, 200 W, heart rate 135 in the first half and 150 in the
    second, so upstream's drift is 135 / 150 - 1 = -10.0 %."""

    def crc16(data: bytes) -> int:
        crc = 0
        for byte in data:
            crc ^= byte
            for _ in range(8):
                crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
        return crc

    # A definition (local type 0) of global message 20, record: timestamp, heart_rate and power; then the records.
    body = struct.pack("<BBBHB", 0x40, 0, 0, 20, 3) + bytes((253, 4, 0x86, 3, 1, 0x02, 7, 2, 0x84))
    for i in range(480):
        body += struct.pack("<BIBH", 0, 1_100_000_000 + 10 * i, 135 if i < 240 else 150, 200)
    out = struct.pack("<BBHI4sH", 14, 0x20, 2132, len(body), b".FIT", 0) + body
    return out + struct.pack("<H", crc16(out))


def selfcheck() -> None:
    """Import every upstream helper this module uses; raise if one is missing.

    launch.patch() calls it at Docker build time, so an upstream bump that
    drops or renames one fails the build instead of the weekly report.
    """
    from garminconnect import Garmin
    from garmin_mcp.activity_analysis import (  # noqa: F401 - _parse_fit runs both
        FITPARSE_AVAILABLE,
        _compute_hr_drift,
        _extract_fit_bytes,
        _parse_fit,
    )
    from garmin_mcp.training import _select_training_device  # noqa: F401

    missing = [name for name in _CLIENT_METHODS if not callable(getattr(Garmin, name, None))]
    if missing:
        raise RuntimeError(f"garminconnect.Garmin lacks {', '.join(missing)}")
    if not hasattr(Garmin, "ActivityDownloadFormat") or not hasattr(Garmin.ActivityDownloadFormat, "ORIGINAL"):
        raise RuntimeError("garminconnect.Garmin.ActivityDownloadFormat.ORIGINAL is missing")
    if not FITPARSE_AVAILABLE:
        raise RuntimeError("fitparse is not installed (upstream requires it for FIT analysis)")
    session = _parse_fit(_drift_probe(), include_records=False).get("session") or {}
    drift = (session.get("hr_drift") or {}).get("hr_drift_pct")
    if not isinstance(drift, float) or abs(drift + 10.0) > 0.05:
        raise RuntimeError(
            "garmin_mcp.activity_analysis._parse_fit no longer gives session.hr_drift.hr_drift_pct as the change of "
            "power per heartbeat from the first half to the second, which decoupling_pct reports"
        )
