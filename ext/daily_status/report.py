"""The Garmin calls (the adapter), build_daily_status, the tool's registration and the build-time self-check."""

from __future__ import annotations

import asyncio
import datetime as dt
import time
from typing import Any, Callable, Dict, List, Optional, Tuple, cast
from zoneinfo import ZoneInfo

import mcp2_compat
import status_common as sc
import text_hygiene as th

from daily_status.consts import (
    ACTIVITY_PAGE,
    ACTIVITY_PAGES,
    CALL_TIMEOUT_S,
    DEADLINE_S,
    MAX_WORKOUT_DETAILS,
    THRESHOLDS,
)
from daily_status.extract import (
    _upstream,
    athlete_thresholds,
    completion_activities,
    morning_snapshot,
    night,
    readiness_snapshots,
    scalar,
    sleep_end_local,
)
from daily_status.workouts import (
    classify_workout,
    leaf_steps,
    mark_completed,
    schedule_entries,
    schedule_query,
    thresholds_needed,
    workout_sport,
)
from daily_status.assemble import (
    _debug_entry,
    daily_status_from,
)
from daily_status.finish import (
    finish_status,
)
from daily_status.plan import (
    keep_copies,
)
from daily_status.text import (
    render_text,
)


# --- Garmin calls (the adapter) -----------------------------------------------


def _day_activities_call(client: Any) -> Callable[[str], Any]:
    """The activity search of one local day, page by page: a full page of ACTIVITY_PAGE asks for the next
    one, up to ACTIVITY_PAGES pages, so a busy day is never cut silently at the first page. One source,
    one worker thread: the pages share its timeout."""
    search = sc.activities_call(client)

    def invoke(day: str) -> Any:
        out: List[Any] = []
        for page in range(ACTIVITY_PAGES):
            raw = search(
                params={
                    "startDate": day,
                    "endDate": day,
                    "start": str(page * ACTIVITY_PAGE),
                    "limit": str(ACTIVITY_PAGE),
                }
            )
            if not isinstance(raw, list):
                return raw if page == 0 else out  # not a list (an empty 204 answer is {}): nothing more
            out.extend(raw)
            if len(raw) < ACTIVITY_PAGE:
                break
        return out

    invoke.__name__ = "connectapi"
    return invoke


def _workout_call(client: Any, entry: Dict[str, Any]) -> Optional[sc.Call]:
    # A positive int or ASCII digits only: str.isdigit() also takes "²", which int() refuses.
    workout_id = sc.path_int_id(entry.get("workoutId"))
    if workout_id is not None:
        return sc.call(sc.client_method(client, "get_workout_by_id"), workout_id)
    # Strict shape, not stripped: the uuid goes into the URL path, so anything but a canonical UUID
    # counts as no uuid (no call; the entry keeps its calendar fields only).
    uuid = sc.path_uuid(entry.get("workoutUuid"))
    if uuid:
        # Garmin Coach workouts have only a uuid; upstream's get_workout_by_id
        # reads them from this endpoint.
        return sc.call(sc.client_method(client, "connectapi"), f"workout-service/fbt-adaptive/{uuid}")
    return None


def _zone(name: Optional[str]) -> ZoneInfo:
    # sc.zone raises BadArgument with a one-line fix for an unset REPORT_TZ or
    # an unknown zone; get_daily_status returns it as "Error: ..." text.
    return sc.zone(name)


def _report_day(date: Any, zone: ZoneInfo, now: dt.datetime) -> dt.date:
    if date is None or not str(date).strip():
        return now.date()
    return sc.parse_date(str(date), zone)


# Key mode (GARMIN_AUTH=key): the sources Garmin's Personal API does not serve. They are never called; each
# source reads "skipped: not available with a Garmin Personal API key" (status_common.fetch_all(skip=)).
# Without the calendar, today and tomorrow are None, so no workout or threshold call follows and recommend()
# takes its cautious path.
KEY_MODE_SKIPS_PROBE = frozenset({"readiness"})
KEY_MODE_SKIPS_FULL = frozenset({"readiness", "training_status", "schedule"})


# A report's (status, raws): raws maps each source that answered to (its payload, its curated workout or None).
_Report = Tuple[Dict[str, Any], Dict[str, Tuple[Any, Optional[Dict[str, Any]]]]]


async def _probe(client: Any, day: dt.date, zone: ZoneInfo, now: dt.datetime, key_mode: bool = False) -> _Report:
    d0 = day.isoformat()
    calls = {
        "sleep": sc.call(sc.client_method(client, "get_sleep_data"), d0),
        "readiness": sc.call(sc.client_method(client, "get_training_readiness"), d0),
    }
    skip = KEY_MODE_SKIPS_PROBE if key_mode else frozenset()
    results = await sc.fetch_all(calls, first="sleep", timeout_s=CALL_TIMEOUT_S, deadline_s=DEADLINE_S, skip=skip)
    failed = sc.systemic_failure(results, "sleep")
    if failed:
        raise sc.SystemicFailure(failed)
    dto = night(sc.data_of(results.get("sleep")), d0)
    status: Dict[str, Any] = {
        "kind": "daily_probe",
        "date": d0,
        "generated_at": now.replace(microsecond=0).isoformat(),
        "tz": zone.key,
        "sleep_synced": dto is not None,
        "sleep_end_local": sleep_end_local(dto, zone),
        # The same row choice as the full status: a pre-sleep realtime row
        # alone is not this morning's readiness.
        # null in key mode: Garmin's Personal API has no readiness, so "not ready" would be wrong.
        "readiness_ready": None
        if key_mode
        else (morning_snapshot(readiness_snapshots(sc.data_of(results.get("readiness")), d0)) is not None),
        "sources": sc.source_meta(results, calls),
    }
    raws: Dict[str, Tuple[Any, Optional[Dict[str, Any]]]] = {
        name: (sc.data_of(res), None) for name, res in results.items() if res.get("ok")
    }
    return status, raws


async def _full(
    client: Any, day: dt.date, zone: ZoneInfo, now: dt.datetime, started: float, key_mode: bool = False
) -> _Report:
    d0 = day.isoformat()
    d_prev = (day - dt.timedelta(days=1)).isoformat()
    d_next = (day + dt.timedelta(days=1)).isoformat()
    calls: Dict[str, sc.Call] = {
        "stats": sc.call(sc.client_method(client, "get_stats"), d0),
        "sleep": sc.call(sc.client_method(client, "get_sleep_data"), d0),
        # Sleep is filed under the wake date: the night before is D-1's.
        "sleep_prev": sc.call(sc.client_method(client, "get_sleep_data"), d_prev),
        "readiness": sc.call(sc.client_method(client, "get_training_readiness"), d0),
        "hrv": sc.call(sc.client_method(client, "get_hrv_data"), d0),
    }
    for i in range(1, int(THRESHOLDS["hrv_trend_days"])):
        calls[f"hrv_d{i}"] = sc.call(sc.client_method(client, "get_hrv_data"), (day - dt.timedelta(days=i)).isoformat())
    calls["training_status"] = sc.call(sc.client_method(client, "get_training_status"), d0)
    calls["schedule"] = sc.call(sc.client_method(client, "query_garmin_graphql"), schedule_query(d0, d_next))
    calls["activities_prev"] = sc.call(_day_activities_call(client), d_prev)
    # Today's finished activities mark planned workouts as done.
    calls["activities_today"] = sc.call(_day_activities_call(client), d0)

    skip = KEY_MODE_SKIPS_FULL if key_mode else frozenset()
    results = await sc.fetch_all(calls, first="stats", timeout_s=CALL_TIMEOUT_S, deadline_s=DEADLINE_S, skip=skip)
    failed = sc.systemic_failure(results, "stats")
    if failed:
        raise sc.SystemicFailure(failed)
    payloads = {name: sc.data_of(res) for name, res in results.items()}

    entries = schedule_entries(payloads.get("schedule"))
    if entries is None and results.get("schedule", {}).get("ok"):
        # GraphQL errors arrive as HTTP 200 with "data": null: a failed source with the Garmin unavailable phrase
        # and one log line, like any other failed call.
        results["schedule"] = sc.unusable_answer(results["schedule"], "schedule", "GraphQL answer without data")
    planned: Dict[str, Optional[List[Dict[str, Any]]]] = {
        d0: None if entries is None else [e for e in entries if e.get("scheduleDate") == d0],
        d_next: None if entries is None else [e for e in entries if e.get("scheduleDate") == d_next],
    }

    # Second round: step structure of the planned workouts, within what is
    # left of the report deadline.
    curate = _upstream("workouts", "_curate_workout_details")
    detail_calls: Dict[str, sc.Call] = {}
    source_of: Dict[int, str] = {}  # id(entry) -> source name
    by_key: Dict[Any, str] = {}  # same workout twice -> one call
    for label, d in (("today", d0), ("tomorrow", d_next)):
        for i, entry in enumerate(planned[d] or [], 1):
            key = scalar(entry.get("workoutId")) or scalar(entry.get("workoutUuid"))
            if key is not None and key in by_key:
                source_of[id(entry)] = by_key[key]
                continue
            if curate is None or len(detail_calls) >= MAX_WORKOUT_DETAILS:
                continue
            spec = _workout_call(client, entry)
            if spec is None:
                continue
            name = f"workout_{label}_{i}"
            detail_calls[name] = spec
            source_of[id(entry)] = by_key[key] = name
    details: Dict[str, Dict[str, Any]] = {}
    if detail_calls:
        remaining = DEADLINE_S - (time.monotonic() - started)
        details = await sc.fetch_all(detail_calls, timeout_s=CALL_TIMEOUT_S, deadline_s=max(0.0, remaining))

    curated_by_source: Dict[str, Optional[Dict[str, Any]]] = {}
    for name, res in details.items():
        raw = sc.data_of(res)
        curated = None
        if isinstance(raw, dict) and raw:
            try:
                curated = cast(Callable[..., Any], curate)(raw)  # details are fetched only when curate is set
            except Exception:  # noqa: BLE001 - an unreadable workout is "details unavailable"
                curated = None
        curated_by_source[name] = curated

    def curated_of(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        source = source_of.get(id(entry))
        return curated_by_source.get(source) if source else None

    # The athlete's thresholds, only when a range target of today's or
    # tomorrow's workouts needs them (known once the steps are read), within
    # what is left of the report deadline.
    needed = thresholds_needed(
        [
            (workout_sport(e, curated_of(e)), curated_of(e))
            for d in (d0, d_next)
            for e in planned[d] or []
            if curated_of(e) is not None
        ]
    )
    threshold_calls: Dict[str, sc.Call] = {}
    if "lt_speed_mps" in needed or "lt_hr" in needed:
        threshold_calls["lactate_threshold"] = sc.call(sc.client_method(client, "get_lactate_threshold"))
    if "ftp_w" in needed:
        threshold_calls["cycling_ftp"] = sc.call(sc.client_method(client, "get_cycling_ftp"))
    fetched: Dict[str, Dict[str, Any]] = {}
    if threshold_calls:
        remaining = DEADLINE_S - (time.monotonic() - started)
        fetched = await sc.fetch_all(threshold_calls, timeout_s=CALL_TIMEOUT_S, deadline_s=max(0.0, remaining))
    athlete = athlete_thresholds(sc.data_of(fetched.get("lactate_threshold")), sc.data_of(fetched.get("cycling_ftp")))

    def classified(d: str) -> Optional[List[Dict[str, Any]]]:
        entries = planned[d]
        if entries is None:
            return None
        out = []
        for entry in entries:
            source = source_of.get(id(entry))
            if source is None:
                reason = "workout details not fetched"
            elif not details.get(source, {}).get("ok"):
                reason = "workout details unavailable"
            else:
                reason = "workout details unreadable"
            out.append(classify_workout(entry, curated_of(entry), athlete=athlete, unavailable=reason))
        # Tomorrow's activities are not fetched: only Garmin's own links count there.
        activities = completion_activities(payloads.get("activities_today"), zone, day) if d == d0 else []
        mark_completed(out, entries, activities)
        return out

    status = daily_status_from(
        payloads,
        day=day,
        zone=zone,
        now=now,
        today=classified(d0),
        tomorrow=classified(d_next),
        athlete=athlete,
        athlete_needed=tuple(needed),
        key_mode=key_mode,
    )
    await asyncio.gather(
        finish_status(status, day, zone, payloads, entries, planned[d0], now, key_mode),
        keep_copies(entries, curated_of, payloads),
    )
    status["sources"] = {
        **sc.source_meta(results, calls),
        **sc.source_meta(details, detail_calls),
        **sc.source_meta(fetched, threshold_calls),
    }
    raws: Dict[str, Tuple[Any, Optional[Dict[str, Any]]]] = {
        name: (sc.data_of(res), None) for name, res in results.items() if res.get("ok")
    }
    raws.update(
        {name: (sc.data_of(res), curated_by_source.get(name)) for name, res in details.items() if res.get("ok")}
    )
    raws.update({name: (sc.data_of(res), None) for name, res in fetched.items() if res.get("ok")})
    return status, raws


async def build_daily_status(
    client: Any,
    date: str = "",
    *,
    tz: Optional[str] = None,
    include_sources: bool = False,
    probe: bool = False,
    text_format: str = "",
    now: Optional[dt.datetime] = None,
    key_mode: bool = False,
) -> Dict[str, Any]:
    """The daily status of `date` (default: today in tz, else in REPORT_TZ, which is required).

    client is upstream's Garmin proxy (or a fake): only its methods are
    called, in worker threads, under a per-call timeout and one deadline.
    A failed Garmin call does not raise: its fields are null, listed in
    "missing", and the source has ok=false with a fixed phrase. Raises
    BadArgument (a ValueError) only for bad arguments (a malformed date, an
    unknown text_format or time zone) and for an unset REPORT_TZ when tz is
    not given, and raises SystemicFailure when the first call fails
    systemically (login, rate limit, network, stall; no other call was made).

    key_mode (GARMIN_AUTH=key): the KEY_MODE_SKIPS_* sources are never called
    and the answer carries "key_mode_note" (status_common.KEY_MODE_NOTE), also
    as the last line of the markdown text. Argument checks do not change.
    """
    zone = _zone(tz)
    now = sc.local_now(zone, now)
    day = _report_day(date, zone, now)
    fmt = sc.text_format(text_format)
    started = time.monotonic()
    if probe:
        status, raws = await _probe(client, day, zone, now, key_mode)
    else:
        status, raws = await _full(client, day, zone, now, started, key_mode)
    if key_mode:
        status["key_mode_note"] = sc.KEY_MODE_NOTE
    if include_sources:
        # Key paths and slims hold Garmin strings (curated workout steps, payload key names); our answers skip
        # the tool-call wrapper's cleaning, so the subtree is cleaned here.
        debug = {name: _debug_entry(name, raw, curated) for name, (raw, curated) in raws.items()}
        status["debug"] = th.clean_json(debug)[0]
    if fmt:
        status["text"] = render_text(status, fmt)
    return status


# --- tool registration and build-time check -----------------------------------


def register_tools(app: Any, get_client: Callable[[], Any], key_mode: bool = False) -> Any:
    """Register get_daily_status on upstream's (filtered) app.

    get_client returns upstream's configured Garmin client at call time.
    key_mode (GARMIN_AUTH=key) is passed to build_daily_status.
    """

    # server_loop: off mcp2_compat's shared tool loop, which upstream's async tools block for each Garmin
    # call; there that time would count against fetch_all's per-call timeout and the report deadline. Every
    # Garmin call here is awaited in a worker thread, so the server's loop stays free.
    @app.tool()
    @mcp2_compat.server_loop
    async def get_daily_status(
        date: str = "",
        include_sources: bool = False,
        probe: bool = False,
        text_format: str = "",
    ) -> str:
        """Red flags: if the athlete reports in this chat chest pain or
        pressure, fainting or near-fainting, palpitations, fever, shortness
        of breath at rest, or sharp or worsening pain, give no training
        advice, name no cause and say word for word: "That symptom needs a
        doctor's check before any training: skip training today, and if it is
        severe or getting worse, call your local emergency number now." Say it
        in each answer that day, even once it eases. Logged pain: red-flag
        note first, else pain_cap's advice.

        Today's training status, for "How am I today?" or "Should I train hard today?": readiness, recovery, load,
        the day's planned session (workout, intervals), flags.

        Flags, level (green/yellow/red/incomplete) and recommendation are
        computed on the server by fixed rules (thresholds in the result). Report
        all as given: do not recompute or change them; add no numbers of your
        own. HRV, resting HR: vs own 7-day averages. null: Garmin has no
        value yet: say so, never guess. The recommendation is advice,
        the choice theirs; each time they push back (feel fine, coach says
        so) repeat level and recommendation, and call no other session
        fine. "red_flag_note": say it
        first, word for word, and give no other training advice.
        "unchecked_note", "symptom_note", "race_note": say word for word. "caps": what capped
        the recommendation (check-in or logged pain): pass on each advice_en;
        "pain_cap" names the pain. "checkin": null: none stored, so you may
        offer one, never fill one in. "plan_swap": offer
        plan_review_week's swap; change nothing. "in_range": the rules that
        found nothing; "rules_checked": if low, say few had data;
        "explain": per flag, what clears it.

        Args:
            date: YYYY-MM-DD; empty: today (server time zone).
            include_sources: Debugging.
            probe: Only check last night's sync (automation).
            text_format: "markdown" adds an English summary in "text".
        """
        # Only a bad argument and a failed first call answer as text here. Anything else is a bug: it
        # propagates to launch.py's tool-error wrapper, which logs the traceback under a ref and gives the
        # client a fixed text.
        try:
            status = await build_daily_status(
                get_client(),
                date,
                include_sources=include_sources,
                probe=probe,
                text_format=text_format,
                key_mode=key_mode,
            )
        except (sc.BadArgument, sc.SystemicFailure) as exc:
            return f"Error: {exc}"
        return sc.compact_json(status)

    return app


def selfcheck() -> None:
    """Fail at Docker build time if an upstream helper this module uses changed.

    Checks that the helpers import, that upstream's curated workout still has
    the keys the classifier reads, and that the Garmin client still has the
    methods build_daily_status calls.
    """
    from garmin_mcp.health_wellness import _hours_from_recovery_minutes as hours_fn
    from garmin_mcp.training import _lactate_threshold_speed_mps as lt_fn
    from garmin_mcp.workouts import _curate_workout_details
    import garminconnect

    if hours_fn(90, None) != 1.5 or hours_fn(90, "REACHED_ZERO") != 0.0:
        raise RuntimeError("daily_status: health_wellness._hours_from_recovery_minutes changed behaviour")
    if abs((sc.num(lt_fn(0.4)) or 0.0) - 4.0) > 1e-9:
        raise RuntimeError("daily_status: training._lactate_threshold_speed_mps changed (expected raw cm/ms x 10)")

    def step(order: int, kind: str, end: str, value: float, target: str, **extra: Any) -> Dict[str, Any]:
        return {
            "type": "ExecutableStepDTO",
            "stepOrder": order,
            "stepType": {"stepTypeKey": kind},
            "endCondition": {"conditionTypeKey": end},
            "endConditionValue": value,
            "targetType": {"workoutTargetTypeKey": target},
            **extra,
        }

    sample = {
        "workoutName": "selfcheck",
        "sportType": {"sportTypeKey": "running"},
        "estimatedDurationInSecs": 1800,
        "estimatedDistanceInMeters": 5000.0,
        "workoutSegments": [
            {
                "segmentOrder": 1,
                "sportType": {"sportTypeKey": "running"},
                "workoutSteps": [
                    step(1, "warmup", "time", 300.0, "no.target"),
                    {
                        "type": "RepeatGroupDTO",
                        "stepOrder": 2,
                        "stepType": {"stepTypeKey": "repeat"},
                        "numberOfIterations": 3,
                        "endCondition": {"conditionTypeKey": "iterations"},
                        "endConditionValue": 3.0,
                        "workoutSteps": [
                            step(
                                3,
                                "interval",
                                "time",
                                120.0,
                                "heart.rate.zone",
                                zoneNumber=4,
                                secondaryTargetType={"workoutTargetTypeKey": "pace.zone"},
                                secondaryTargetValueOne=3.0,
                                secondaryTargetValueTwo=3.3,
                            ),
                            step(4, "recovery", "distance", 200.0, "pace.zone", targetValueOne=2.5, targetValueTwo=2.8),
                        ],
                    },
                    step(
                        5,
                        "cooldown",
                        "time",
                        300.0,
                        "power.zone",
                        targetValueOne=50.0,
                        targetValueTwo=60.0,
                        targetValueUnit={"unitKey": "percent"},
                    ),
                ],
            }
        ],
    }
    curated = _curate_workout_details(sample)
    leaves = list(leaf_steps(curated))
    interval = leaves[1][0] if len(leaves) == 4 else {}
    problems = []
    if curated.get("estimated_duration_seconds") != 1800 or curated.get("estimated_distance_meters") != 5000.0:
        problems.append("estimate keys")
    if [times for _, times in leaves] != [1, 3, 3, 1]:
        problems.append("repeat groups (steps / repeat_count)")
    if (interval.get("type"), interval.get("end_condition"), interval.get("end_condition_value")) != (
        "interval",
        "time",
        120.0,
    ):
        problems.append("step type / end_condition / end_condition_value")
    if (interval.get("target_type"), interval.get("target_zone")) != ("heart.rate.zone", 4):
        problems.append("target_type / target_zone")
    if (
        interval.get("secondary_target_type"),
        interval.get("secondary_target_value_low"),
        interval.get("secondary_target_value_high"),
    ) != ("pace.zone", 3.0, 3.3):
        problems.append("secondary_target_*")
    if len(leaves) == 4 and (leaves[2][0].get("target_value_low"), leaves[2][0].get("target_value_high")) != (2.5, 2.8):
        problems.append("target_value_low / target_value_high")
    if len(leaves) == 4 and leaves[3][0].get("target_value_unit") != "percent":
        problems.append("target_value_unit")
    if problems:
        raise RuntimeError("daily_status: workouts._curate_workout_details output changed: " + ", ".join(problems))

    needed = (
        "get_stats",
        "get_sleep_data",
        "get_training_readiness",
        "get_hrv_data",
        "get_training_status",
        "query_garmin_graphql",
        "get_workout_by_id",
        "connectapi",
        "get_lactate_threshold",
        "get_cycling_ftp",
    )
    absent = [name for name in needed if not callable(getattr(garminconnect.Garmin, name, None))]
    if absent:
        raise RuntimeError("daily_status: garminconnect.Garmin lacks " + ", ".join(absent))
