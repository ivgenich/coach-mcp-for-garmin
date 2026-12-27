"""analyze_activity's Garmin calls: the calls, the FIT file read in a slot, build_inputs, the history
worker's analysis and the store hook."""

from __future__ import annotations

import asyncio
import concurrent.futures
import datetime as dt
import os
import sys
import time
from typing import Any, Coroutine, Dict, List, Mapping, Optional, Sequence, Tuple

import daily_status as ds
import garmin_lists as gl
import status_common as sc
import text_hygiene as th

from analyze_activity.rules import (
    APP_NAME_PREFIX,
    CALL_TIMEOUT_S,
    COPY_TIMEOUT_S,
    DEADLINE_S,
    FIT_BUSY_DEFER_S,
    FIT_BUSY_GROUP,
    FIT_BUSY_TEXT,
    FIT_PARSE_S,
    FIT_SLOT_POLL_S,
    FIT_SLOT_WAIT_S,
    FORMATS,
    LOG,
    MOVED_EARLY_DAYS,
    MOVED_LATE_DAYS,
    NO_ACTIVITY_TEXT,
    RULES,
    SAVED_COPY,
    SWIM_HISTORY_WEEKS,
    _FIT_SLOTS,
)
from analyze_activity.laps import _bad, activity_facts, lap_gaps, laps_from_splits, match_steps
from analyze_activity.legs import is_multisport, leg_calls, read_legs
from analyze_activity.answer import analysis_from, swim_estimate
from analyze_activity.stored import _swim_feedback, derive, extract_from


# --- Garmin calls -----------------------------------------------------------------------------------------------


def _why(result: Optional[Mapping[str, Any]], default: str) -> str:
    if isinstance(result, Mapping) and not result.get("ok") and result.get("error"):
        return str(result["error"])
    return default


def _failed(result: Optional[Mapping[str, Any]]) -> bool:
    """True when a call was made and failed (an error, a timeout, skipped at the deadline), not when Garmin
    answered that it has nothing (no_data)."""
    import tool_errors

    return isinstance(result, Mapping) and not result.get("ok") and result.get("group") != tool_errors.NO_DATA


def _source_failed(inputs: Dict[str, Any], name: str) -> None:
    """Note a source of the stored parts that failed in this call (store_analysis then keeps a stored row)."""
    inputs.setdefault("failed_sources", []).append(name)


def _shifted(day: str, days: int) -> str:
    return (dt.date.fromisoformat(day) + dt.timedelta(days=days)).isoformat()


def _workout_name(value: Any) -> Optional[str]:
    """A workout's or an activity's name to compare, without the prefix an app puts before the workout's name."""
    if not isinstance(value, str):
        return None
    name: Optional[str] = th.name_or_none(APP_NAME_PREFIX.sub("", value, count=1))
    return name


def _link_entry(
    entries: Sequence[Mapping[str, Any]], activity: Mapping[str, Any], activity_id: int, sport: str, day: str
) -> Tuple[Optional[Mapping[str, Any]], Optional[str]]:
    """The calendar entry this activity did, or why there is none: the one Garmin linked; else the only one of the
    sport with the activity's workout id, else with its exact name (_workout_name), that day before a day nearby
    (_calls); else the day's only one of the sport. A name is only compared, never put in an answer."""
    for e in entries:
        if sc.path_int_id(e.get("associatedActivityId")) == activity_id:
            return e, None
    free = [e for e in entries if sc.sport_group(e.get("workoutType")) == sport and not e.get("associatedActivityId")]
    same = [e for e in free if e.get("scheduleDate") in (None, day)]
    workout_id, name = activity_facts(activity)["workout_id"], _workout_name(activity.get("activityName"))
    named = [e for e in free if workout_id is not None and sc.path_int_id(e.get("workoutId")) == workout_id]
    named = named or [e for e in free if name is not None and _workout_name(e.get("workoutName")) == name]
    named = [e for e in named if e in same] or named
    if len(named) == 1:
        return named[0], None
    if len(same) == 1:
        return same[0], None
    if len(same) > 1:
        return None, "several planned workouts of this sport that day; none is linked to the activity"
    return None, "no planned workout of this sport on the Garmin calendar that day"


def _sure(entry: Optional[Mapping[str, Any]], activity: Mapping[str, Any], activity_id: int) -> bool:
    """True when the entry is the activity's by Garmin's link, its workout id or its exact name; False for one that is
    only the day's only one of the sport."""
    if entry is None:
        return False
    if sc.path_int_id(entry.get("associatedActivityId")) == activity_id:
        return True
    workout_id = activity_facts(activity)["workout_id"]
    if workout_id is not None and sc.path_int_id(entry.get("workoutId")) == workout_id:
        return True
    name = _workout_name(activity.get("activityName"))
    return name is not None and _workout_name(entry.get("workoutName")) == name


async def _saved_copy(
    inputs: Dict[str, Any],
    facts: Mapping[str, Any],
    workout_id: Optional[int],
    entries: Sequence[Mapping[str, Any]] = (),
    must_fit: bool = False,
) -> bool:
    """ANALYSIS_STORE=on: the server's own copy of the planned workout into `inputs` (workout_copies.py), for one
    Garmin's calendar no longer gives; never one the calendar (`entries`) links to another activity. False, and
    nothing changed, without one, with the switch off, or (must_fit) when the laps do not meet its steps."""
    module = sys.modules.get("workout_copy_tools")
    if module is None or not module.on():
        return False
    import activity_feedback

    activity = inputs["activity"]
    owner, day = activity_feedback.owner_profile(activity), dt.date.fromisoformat(facts["date"])
    done = [
        (sc.strict_date(e.get("scheduleDate")), sc.path_int_id(e.get("workoutId")))
        for e in entries
        if e.get("associatedActivityId") and sc.path_int_id(e["associatedActivityId"]) != inputs["activity_id"]
    ]
    work = asyncio.to_thread(module.find, owner, facts["sport"], day, workout_id, activity.get("activityName"), done)
    try:
        found = await asyncio.wait_for(work, COPY_TIMEOUT_S)
    except asyncio.TimeoutError:
        LOG.warning("analyze_activity: the copies of the planned workouts did not answer in time")
        return False
    if found is None or (must_fit and match_steps(inputs.get("laps") or [], found["workout"])[1] is None):
        return False
    inputs.pop("workout_why", None)
    inputs.update(workout=found["workout"], workout_source=SAVED_COPY)
    if found["day"] != day:
        inputs["planned_date"] = found["day"].isoformat()
    return True


def _odd_steps(steps: Any) -> bool:
    """True when a planned step (repeats walked) has a type, count, end or target of the wrong type: read as none, a
    recovery would count as a work rep and a target would be another one."""
    if gl.absent(steps):
        return False
    if not isinstance(steps, list):
        return True
    numbers = ("endConditionValue", "targetValueOne", "targetValueTwo", "numberOfIterations")
    for step in steps:
        if not isinstance(step, dict) or any(gl.odd_number(step.get(key)) for key in numbers):
            return True
        kind = step.get("stepType")
        key = kind.get("stepTypeKey") if isinstance(kind, dict) else kind
        if not gl.absent(key) and (not isinstance(kind, dict) or not isinstance(key, str)):
            return True
        if _odd_steps(step.get("workoutSteps")):
            return True
    return False


def _curate(raw: Any) -> Optional[Dict[str, Any]]:
    curate = ds._upstream("workouts", "_curate_workout_details")
    if curate is None or not isinstance(raw, dict) or not raw:
        return None
    segments = raw.get("workoutSegments")
    whole = gl.absent(segments) or (isinstance(segments, list) and all(isinstance(s, dict) for s in segments))
    if not whole or any(_odd_steps(s.get("workoutSteps")) for s in segments or []):
        LOG.warning("analyze_activity: a planned workout's step has an unexpected shape; it is reported as missing")
        return None
    try:
        out = curate(raw)
    except Exception:  # noqa: BLE001 - an unreadable workout is no workout
        return None
    return out if isinstance(out, dict) else None


def _calls(
    client: Any, number: int, facts: Mapping[str, Any], key_mode: bool, store_only: bool = False
) -> Dict[str, sc.Call]:
    """The second round: the laps, the calendar around the day, the sport's threshold and the context. store_only
    (analyze_for_store, the history worker): only the laps and a ride's FTP; never the calendar, which the
    worker's guarded client does not read (a GraphQL POST)."""
    day, sport = facts["date"], facts["sport"]
    calls: Dict[str, sc.Call] = {
        "laps": sc.call(sc.client_method(client, "download_activity" if key_mode else "get_activity_splits"), number)
    }
    if not store_only and is_multisport(facts["activity"]):
        calls.update(leg_calls(client, facts["activity"]))
    if store_only:
        if not key_mode and sport == "bike":
            calls["ftp"] = sc.call(sc.client_method(client, "get_cycling_ftp"))
        return calls
    if day:
        prev = (dt.date.fromisoformat(day) - dt.timedelta(days=1)).isoformat()
        search = sc.activities_call(client)
        calls["sleep"] = sc.call(sc.client_method(client, "get_sleep_data"), day)
        calls["previous"] = sc.call(search, params={"startDate": prev, "endDate": prev, "start": "0", "limit": "50"})
        if not key_mode:
            calls["readiness"] = sc.call(sc.client_method(client, "get_training_readiness"), day)
            first, last = _shifted(day, -MOVED_LATE_DAYS), _shifted(day, MOVED_EARLY_DAYS)
            calls["schedule"] = sc.call(
                sc.client_method(client, "query_garmin_graphql"), ds.schedule_query(first, last)
            )
        if sport == "swim" and facts["pool"]:
            first_day = (dt.date.fromisoformat(day) - dt.timedelta(days=7 * SWIM_HISTORY_WEEKS)).isoformat()
            params = {"startDate": first_day, "endDate": day, "start": "0", "limit": "200", "activityType": "swimming"}
            calls["swims"] = sc.call(search, params=params)
    if not key_mode and sport == "bike":
        calls["ftp"] = sc.call(sc.client_method(client, "get_cycling_ftp"))
    if not key_mode and sport == "run":
        calls["lactate"] = sc.call(sc.client_method(client, "get_lactate_threshold"))
    return calls


def _parse_fit(raw: Any) -> Dict[str, Any]:
    """analyze_fit.parse in the calling (worker) thread, holding one of the FIT_SLOTS taken for it."""
    import analyze_fit

    try:
        return analyze_fit.parse(raw, deadline=time.monotonic() + FIT_PARSE_S)
    finally:
        _FIT_SLOTS.release()


class FitBusy(Exception):
    """Every FIT slot stayed taken (FIT_PARSES_MAX files being read) for as long as the caller would wait."""

    __module__ = "analyze_activity"  # log lines name it module.Class (log_privacy), in every file of the package


async def _fit_slot(wait_s: float) -> bool:
    """Take one of the FIT_SLOTS, waiting up to `wait_s` seconds (polled, so a cancelled wait holds no slot)."""
    deadline = time.monotonic() + wait_s
    while not _FIT_SLOTS.acquire(blocking=False):
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(FIT_SLOT_POLL_S)
    return True


async def _read_fit(raw: Any, wait_s: float = 0.0) -> Dict[str, Any]:
    """The parsed FIT file, read off the event loop (FIT_PARSE_S, FIT_PARSES_MAX); FitUnreadable with a fixed
    text when it cannot be read or takes too long; FitBusy when every slot stays taken for `wait_s` seconds. A
    thread cannot be stopped: one the wait gave up on ends at its own deadline and keeps its slot until then."""
    import analyze_fit

    if not await _fit_slot(wait_s):
        raise FitBusy(FIT_BUSY_TEXT)
    try:
        worker = asyncio.ensure_future(asyncio.to_thread(_parse_fit, raw))
    except BaseException:
        _FIT_SLOTS.release()
        raise
    try:
        return await asyncio.wait_for(asyncio.shield(worker), FIT_PARSE_S + 5.0)
    except asyncio.TimeoutError:
        worker.add_done_callback(lambda done: done.cancelled() or done.exception())
        raise analyze_fit.FitTooSlow("the activity file took too long to read") from None


async def _lap_inputs(
    inputs: Dict[str, Any], results: Mapping[str, Dict[str, Any]], key_mode: bool, store_only: bool = False
) -> None:
    """The laps: Garmin's splits in full mode, the FIT file in key mode. The live tool answers without laps when
    every FIT slot is taken; the history worker (store_only) waits for one, then defers the job (FitBusy)."""
    raw_laps = sc.data_of(results.get("laps"))
    if _failed(results.get("laps")):
        _source_failed(inputs, "laps")  # a timeout or a skip: the laps may be there (analyze_for_store)
    if not key_mode:
        inputs["laps"] = laps_from_splits(raw_laps)
        gaps = lap_gaps(raw_laps)
        if gaps:
            LOG.warning("analyze_activity: some laps or lengths were not read; the answer lists them")
            inputs["missing"].extend(gaps)
            _source_failed(inputs, "laps")  # a row stored from whole laps is better than this one
        inputs["laps_why"] = _why(results.get("laps"), "Garmin gave no laps for this activity")
        inputs["hr_strap"] = None
        return
    import analyze_fit

    parsed: Optional[Dict[str, Any]] = None
    try:
        wait_s = FIT_SLOT_WAIT_S if store_only else 0.0
        parsed = await _read_fit(raw_laps, wait_s) if raw_laps is not None else None
    except FitBusy as exc:
        if store_only:
            import jobqueue

            raise jobqueue.Defer(FIT_BUSY_DEFER_S, FIT_BUSY_GROUP) from None
        inputs["laps_why"] = f"the activity file could not be read: {exc}"
    except analyze_fit.FitUnreadable as exc:
        inputs["laps_why"] = f"the activity file could not be read: {exc}"
        if isinstance(exc, analyze_fit.FitTooSlow):
            _source_failed(inputs, "laps")  # the laps are there: the worker retries, a stored row is kept
    if parsed is not None:
        inputs["laps"] = parsed["laps"]
        inputs["fit_steps"] = parsed["steps"] or None
        inputs["pool_m"] = parsed["pool_length_m"]
        inputs["hr_strap"] = parsed["hr_strap"]
    else:
        inputs.setdefault("laps_why", _why(results.get("laps"), "Garmin gave no activity file"))
    if not inputs.get("fit_steps"):
        inputs["workout_why"] = "the activity file holds no workout steps, and the calendar is " + sc.NOT_WITH_KEY


async def _workout_inputs(
    inputs: Dict[str, Any],
    client: Any,
    results: Mapping[str, Dict[str, Any]],
    number: int,
    facts: Mapping[str, Any],
    remaining: float,
) -> None:
    """The linked planned workout (curated), or workout_why. The server's own copy (_saved_copy) stands in for one the
    calendar does not give, and goes before one that is only the day's only one of the sport."""
    entries = ds.schedule_entries(sc.data_of(results.get("schedule")))
    if entries is None:
        inputs["workout_why"] = _why(results.get("schedule"), "the Garmin calendar could not be read")
        _source_failed(inputs, "schedule")
        await _saved_copy(inputs, facts, facts["workout_id"])
        return
    entry, why = _link_entry(entries, inputs["activity"], number, facts["sport"], facts["date"])
    sure = _sure(entry, inputs["activity"], number)
    if not sure and await _saved_copy(inputs, facts, facts["workout_id"], entries, must_fit=entry is not None):
        return
    spec = ds._workout_call(client, dict(entry)) if entry is not None else None
    if spec is None:
        inputs["workout_why"] = why or "the planned workout has no id to read"
        return
    detail = await sc.fetch_all({"workout": spec}, timeout_s=CALL_TIMEOUT_S, deadline_s=remaining)
    curated = _curate(sc.data_of(detail.get("workout")))
    if curated is None:
        inputs["workout_why"] = _why(detail.get("workout"), "the planned workout's steps could not be read")
        if _failed(detail.get("workout")):
            _source_failed(inputs, "workout")
        if (
            sure
            and entry is not None
            and await _saved_copy(inputs, facts, sc.path_int_id(entry.get("workoutId")), entries)
        ):
            return
    elif entry is not None:
        inputs["planned_item"] = (dict(entry), curated)  # keep_copy() keeps it after the answer is made
    inputs["workout"] = curated
    planned = sc.strict_date(entry.get("scheduleDate")) if entry is not None else None
    if planned is not None and planned.isoformat() != facts["date"]:
        inputs["planned_date"] = planned.isoformat()


async def _feedback_inputs(
    inputs: Dict[str, Any], activity: Mapping[str, Any], number: int, day: Optional[str]
) -> None:
    """ACTIVITY_FEEDBACK=on (full mode): the athlete's record of this activity and their earlier records of its
    sport and band. Nothing at all with the switch off; a store failure is one log line and a "missing" entry."""
    import activity_feedback as af

    if not af.enabled():
        return

    def read() -> Tuple[Optional[Dict[str, Any]], Optional[List[Dict[str, Any]]]]:
        fp = af.account_for_activity(activity)
        record = af.activity_feedback(fp, number) if fp is not None else None
        if record is None or fp is None:
            return None, None
        sport, band = record.get("sport"), record.get("intensity_band")
        if sport not in af.SPORTS or band not in af.BANDS or not day:
            return record, None
        history = af.rpe_history(
            fp,
            str(sport),
            str(band),
            before=dt.date.fromisoformat(day),
            days=int(RULES["felt_harder_days"]) - 1,  # rpe_history counts from `before` - 1 - days: day-180..day-1
            limit=int(RULES["felt_harder_records_max"]),
            exclude_activity_id=number,
        )
        return record, history

    try:
        record, history = await asyncio.to_thread(read)
    except Exception as exc:  # noqa: BLE001 - the answer never depends on the feedback store
        LOG.warning("analyze_activity: the activity feedback could not be read (%s)", type(exc).__name__)
        inputs["feedback_why"] = "the feedback database did not answer"
        _source_failed(inputs, "feedback")
        return
    if record is not None:
        inputs["feedback"] = record
        inputs["rpe_history"] = history if record.get("intensity_band") is not None else None
        inputs["swim_feedback"] = _swim_feedback(record)


async def build_inputs(
    client: Any,
    activity_id: Any,
    response_format: str = "concise",
    *,
    key_mode: bool = False,
    store_only: bool = False,
) -> Tuple[Dict[str, Any], str]:
    """(analysis_from's inputs, the format) from the Garmin calls. BadArgument for a bad argument, SystemicFailure
    when the first call fails for every call alike, NoData (NO_ACTIVITY_TEXT) when Garmin has no such activity.
    store_only: the calls the extract needs and no feedback (analyze_for_store); in key mode it waits for a FIT
    slot and raises jobqueue.Defer when none frees up (_lap_inputs)."""
    started = time.monotonic()
    number = sc.path_int_id(activity_id if not isinstance(activity_id, str) else activity_id.strip())
    if number is None:
        raise _bad("activity_id must be a Garmin activity id (digits)")
    fmt = str(response_format or "concise").strip().lower()
    if fmt not in FORMATS:
        raise _bad("response_format must be concise or detailed")
    first = await sc.fetch_all(
        {"activity": sc.call(sc.client_method(client, "get_activity"), number)},
        first="activity",
        timeout_s=CALL_TIMEOUT_S,
        deadline_s=DEADLINE_S,
    )
    failed = sc.systemic_failure(first, "activity")
    if failed:
        raise sc.SystemicFailure(failed)
    activity = sc.data_of(first.get("activity"))
    if not isinstance(activity, dict) or not activity:
        raise sc.NoData(NO_ACTIVITY_TEXT)
    facts = activity_facts(activity)
    day, sport = facts["date"], facts["sport"]
    remaining = max(0.0, DEADLINE_S - (time.monotonic() - started))
    results = await sc.fetch_all(
        _calls(client, number, {**facts, "activity": activity}, key_mode, store_only),
        timeout_s=CALL_TIMEOUT_S,
        deadline_s=remaining,
    )
    inputs: Dict[str, Any] = {
        "activity": activity,
        "activity_id": number,
        "key_mode": key_mode,
        "source": "fit" if key_mode else "splits",
        "missing": [],
    }
    await _lap_inputs(inputs, results, key_mode, store_only)
    if not store_only and is_multisport(activity):
        inputs["legs"] = read_legs(activity, results)
    inputs["thresholds"] = {
        "ftp": sc.data_of(results.get("ftp")),
        "ftp_why": sc.NOT_WITH_KEY if key_mode else _why(results.get("ftp"), "Garmin gave no cycling FTP"),
        "lactate": sc.data_of(results.get("lactate")),
        "lactate_why": sc.NOT_WITH_KEY
        if key_mode
        else _why(results.get("lactate"), "Garmin gave no lactate threshold"),
        "swim_why": _why(results.get("swims"), "the swim list could not be read"),
        "swim_date": day,
    }
    if sport == "bike" and _failed(results.get("ftp")):
        _source_failed(inputs, "ftp")  # a % of FTP target needs it
    swims = sc.data_of(results.get("swims"))
    swim_items = gl.activity_items(swims) if swims is not None else None  # {} (an HTTP 204): no swims
    if day and swim_items is not None:
        inputs["thresholds"]["swim_estimate"] = swim_estimate(swim_items, dt.date.fromisoformat(day))
    inputs["context"] = {
        "sleep": sc.data_of(results.get("sleep")),
        "sleep_why": _why(results.get("sleep"), "Garmin has no synced sleep for that night"),
        "readiness": sc.data_of(results.get("readiness")),
        "readiness_why": _why(results.get("readiness"), "Garmin has no readiness for that morning"),
        "previous": sc.data_of(results.get("previous")),
        "previous_why": _why(results.get("previous"), "the day before's activities could not be read"),
    }
    if store_only and not key_mode:
        inputs["workout_why"] = "the history worker does not read the Garmin calendar"
    elif not key_mode and day and "legs" not in inputs:
        remaining = max(0.0, DEADLINE_S - (time.monotonic() - started))
        await _workout_inputs(inputs, client, results, number, facts, remaining)
    if not key_mode and not store_only:
        await _feedback_inputs(inputs, activity, number, day)
    return inputs, fmt


async def build_analysis(
    client: Any,
    activity_id: Any,
    response_format: str = "concise",
    *,
    key_mode: bool = False,
) -> Dict[str, Any]:
    """The analysis dict (build_inputs, then analysis_from)."""
    inputs, fmt = await build_inputs(client, activity_id, response_format, key_mode=key_mode)
    return analysis_from(inputs, fmt)


def _run(coro: Coroutine[Any, Any, Any]) -> Any:
    """Run `coro` to its end from synchronous code (the history worker's job thread)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _worker_key_mode() -> bool:
    """True when this process reads Garmin with a Personal API key (GARMIN_AUTH=key, the worker's own setting)."""
    import key_mode

    return bool(key_mode.auth_mode(os.environ) == key_mode.MODE_KEY)  # type: ignore[no-untyped-call]


def analyze_for_store(client: Any, activity_id: int) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """analysis_store's Analyzer.analyze: (the stored answer, the extract) of one activity, read through `client`
    (the worker's guarded client) with only the calls the extract needs: in key mode (GARMIN_AUTH=key) the
    activity and its FIT file, as the live tool reads it. ValueError when there is nothing to store (no date or
    no laps); TimeoutError (retried, group unavailable) when the laps call failed without raising in its own
    thread (fetch_all's timeout, a guard wait that ran past it, the deadline), or in key mode when the FIT read
    ran past its time (FitTooSlow): Garmin may well have the laps; the Garmin failures as build_inputs raises them."""
    inputs, _fmt = _run(build_inputs(client, activity_id, "concise", key_mode=_worker_key_mode(), store_only=True))
    sink: Dict[str, Any] = {}
    analysis_from(inputs, "concise", sink)
    extract = extract_from(inputs, sink)
    if extract is None and "laps" in (inputs.get("failed_sources") or ()):
        raise TimeoutError("analysis: the laps call did not answer in time")
    if extract is None:
        raise ValueError("analysis: the activity has no date or no laps to store")
    return derive(extract), extract


async def keep_copy(inputs: Mapping[str, Any]) -> None:
    """ANALYSIS_STORE=on: keep the server's copy of the planned workout this answer read from Garmin. Never raises."""
    module, item = sys.modules.get("workout_copy_tools"), inputs.get("planned_item")
    if module is None or item is None or not module.on():
        return
    try:
        await asyncio.wait_for(asyncio.to_thread(module.keep, [item], None), COPY_TIMEOUT_S)
    except asyncio.TimeoutError:  # the save goes on in its thread; the answer does not wait for it
        LOG.warning("analyze_activity: the copy of the planned workout was not saved in time")


def _recorder() -> Any:
    """analysis_tools when ANALYSIS_STORE=on registered it (its store hook is on), else None. Never imports it."""
    module = sys.modules.get("analysis_tools")
    recording = getattr(module, "recording", None)
    return module if callable(recording) and recording() else None


async def store_analysis(inputs: Mapping[str, Any], sink: Mapping[str, Any]) -> None:
    """ANALYSIS_STORE=on: store derive(extract) through analysis_tools.after_analysis, with the owner profile
    Garmin names for the activity (analysis_tools stores nothing when it is not the bound account). When a source
    of the stored parts failed in this call (the calendar, the planned workout, a ride's FTP, the feedback store:
    inputs["failed_sources"]), a row already stored under these rules is kept, not replaced by the poorer one.
    Nothing with the switch off; never raises and never touches the answer."""
    module = _recorder()
    if module is None:
        return
    try:
        extract = extract_from(inputs, sink)
        if extract is None:
            return
        stored = derive(extract)
        import activity_feedback

        owner = activity_feedback.owner_profile(inputs.get("activity"))
        degraded = bool(inputs.get("failed_sources"))
        await asyncio.to_thread(
            module.after_analysis, inputs.get("activity_id"), stored, extract, owner, keep_stored=degraded
        )
    except Exception as exc:  # noqa: BLE001 - the answer never depends on the store
        LOG.warning("analyze_activity: the analysis was not stored (%s)", type(exc).__name__)
