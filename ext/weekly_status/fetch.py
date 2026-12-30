"""The Garmin calls of a week: round one, the FIT drift cache, and the decoupling and gear chains."""

from __future__ import annotations

import datetime as dt
import threading
from collections import OrderedDict
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Tuple

import status_common as sc

from weekly_status.base import (
    ACTIVITY_LIMIT,
    CALL_TIMEOUT_S,
    DETAILS_MAX_CHART,
    DRIFT_CACHE_SIZE,
    FIT_TIMEOUT_S,
    GEAR_STATS_MAX,
    HRV_WEEKS,
    SCHEDULE_QUERY,
    WEIGHT_LOOKBACK_DAYS,
    _left,
    _skip,
)
from weekly_status.parse import (
    parse_gear,
)
from weekly_status.sections import (
    decoupling_from_details,
    effort_steady,
)


# --- fetching -----------------------------------------------------------------


def key_mode_round1_skips(end: dt.date) -> FrozenSet[str]:
    """Key mode (GARMIN_AUTH=key): the round-1 sources Garmin's Personal API does not serve. They are never
    called; each reads "skipped: not available with a Garmin Personal API key", and activities runs first."""
    return frozenset(
        {"device_last_used", "devices", "schedule"}
        | {f"training_status@{(end - dt.timedelta(days=back)).isoformat()}" for back in (0, 7)}
    )


def _round1_calls(client: Any, start: dt.date, end: dt.date) -> Dict[str, sc.Call]:
    def iso(day: dt.date) -> str:
        return day.isoformat()

    calls: Dict[str, sc.Call] = {
        # Cheap and needed for gear: runs alone first (token refresh, systemic check).
        "device_last_used": sc.call(sc.client_method(client, "get_device_last_used")),
        "devices": sc.call(sc.client_method(client, "get_devices")),
    }
    for back in HRV_WEEKS:
        day = end - dt.timedelta(days=back)
        calls[f"hrv@{iso(day)}"] = sc.call(sc.client_method(client, "get_hrv_data"), iso(day))
    for offset in range(7):
        day = start + dt.timedelta(days=offset)
        calls[f"sleep@{iso(day)}"] = sc.call(sc.client_method(client, "get_sleep_data"), iso(day))
    params = {
        "startDate": iso(end - dt.timedelta(days=13)),
        "endDate": iso(end),
        "start": "0",
        "limit": str(ACTIVITY_LIMIT),
    }
    calls["activities"] = sc.call(sc.activities_call(client), params=params)
    for back in (0, 7):
        day = end - dt.timedelta(days=back)
        calls[f"training_status@{iso(day)}"] = sc.call(sc.client_method(client, "get_training_status"), iso(day))
    calls["schedule"] = sc.call(
        sc.client_method(client, "query_garmin_graphql"),
        {"query": SCHEDULE_QUERY.format(start=iso(start), end=iso(end))},
    )
    calls["weigh_ins"] = sc.call(
        sc.client_method(client, "get_weigh_ins"), iso(end - dt.timedelta(days=WEIGHT_LOOKBACK_DAYS - 1)), iso(end)
    )
    return calls


def _load_fit_helpers() -> Tuple[Any, Callable[..., Any], bool]:
    """(ORIGINAL download format, upstream _parse_fit, fitparse available)."""
    from garminconnect import Garmin
    from garmin_mcp.activity_analysis import FITPARSE_AVAILABLE, _parse_fit

    return Garmin.ActivityDownloadFormat.ORIGINAL, _parse_fit, bool(FITPARSE_AVAILABLE)


_drift_cache: "OrderedDict[Any, Tuple[Any, Any, Dict[str, Any]]]" = OrderedDict()
_drift_lock = threading.Lock()


def _cached_drift(client: Any, parse_fit: Any, activity_id: Any) -> Optional[Dict[str, Any]]:
    """A stored drift result for this activity, from the same client and parser, else None.

    The client and parser are compared by identity, so a re-created client (a
    new login) or another parser reads the file again. The cache lives in
    memory only: every deploy starts empty.
    """
    with _drift_lock:
        entry = _drift_cache.get(activity_id)
        if entry is None or entry[0] is not client or entry[1] is not parse_fit:
            return None
        _drift_cache.move_to_end(activity_id)
        return dict(entry[2])


def _store_drift(client: Any, parse_fit: Any, activity_id: Any, result: Dict[str, Any]) -> None:
    """Keep a drift result; only a found drift is kept, never a failure or None."""
    if result.get("pct") is None:
        return
    with _drift_lock:
        _drift_cache[activity_id] = (client, parse_fit, dict(result))
        _drift_cache.move_to_end(activity_id)
        while len(_drift_cache) > DRIFT_CACHE_SIZE:
            _drift_cache.popitem(last=False)


_FIT_SPORTS = {"cycling": "bike", "e_biking": "bike", "running": "run"}
_LEG_SECONDS_SLACK = 0.05  # Garmin's duration of the activity and the file's timer time differ by seconds
_LEG_LEAD_S = 30.0  # how much closer the analysed leg's duration must be than that of another leg of its sport


def _other_leg(parsed: Any, session: Dict[str, Any], act: Dict[str, Any]) -> bool:
    """Whether upstream analysed another leg of a multisport file than this activity: it takes the file's only ride,
    or else its longest leg, and every leg when the file does not say when the leg was. The leg is this activity
    only with its sport and its duration, and when no other leg fits it about as well (_rival_leg)."""
    if not sc.dig(parsed, "multisport"):
        return False
    if _FIT_SPORTS.get(str(session.get("sport"))) != act.get("sport"):
        return True
    # Upstream gives a missing start time as "". It says in its note when it had to read every leg.
    if not session.get("start_time") or not sc.num(session.get("total_elapsed_time_s")):
        return True
    if "cover all legs" in str(sc.dig(parsed, "analysis_note")):
        return True
    timer, seconds = sc.num(session.get("total_timer_time_s")), sc.num(act.get("seconds"))
    if timer is None or not seconds or abs(timer - seconds) > _LEG_SECONDS_SLACK * seconds:
        return True
    return _rival_leg(parsed, act.get("sport"), seconds, abs(timer - seconds))


def _rival_leg(parsed: Any, sport: Any, seconds: float, off: float) -> bool:
    """Whether another leg of the file could be this activity too: the same sport, a duration within the slack, and
    not clearly further from the activity's duration than the analysed leg, which is `off` seconds from it."""
    for index, leg in enumerate(sc.dig(parsed, "sessions") or []):
        if index == sc.dig(parsed, "analyzed_session_index") or _FIT_SPORTS.get(str(leg.get("sport"))) != sport:
            continue
        timer = sc.num(leg.get("total_timer_time_s")) or sc.num(leg.get("total_elapsed_time_s"))
        if timer is None:
            return True  # a leg of unknown duration cannot be told apart
        other = abs(timer - seconds)
        if other <= _LEG_SECONDS_SLACK * seconds and other - off < _LEG_LEAD_S:
            return True
    return False


def _fit_drift(client: Any, activity_id: Any, act: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Download the original FIT and read upstream's power:HR drift (session.hr_drift)
    -> {pct, basis, steady, variability_index, ascent_m_per_h}.

    steady is effort_steady over the FIT session summary (sub-sport, average and
    normalized power, total ascent, timer time) and the activity's type (act).
    A drift already found for this activity is answered from memory, without
    calling Garmin; the whole result is kept, so steady comes back with it.
    """
    fmt, parse_fit, available = _load_fit_helpers()
    cached = _cached_drift(client, parse_fit, activity_id)
    if cached is not None:
        return cached
    if not available:
        raise RuntimeError("fitparse is not installed")
    raw = sc.client_method(client, "download_activity")(activity_id, dl_fmt=fmt)
    if not raw:
        raise sc.NoData("Garmin returned an empty FIT download")  # source error "no data from Garmin"
    parsed = parse_fit(bytes(raw), include_records=False)
    session = sc.dig(parsed, "session")
    session = session if isinstance(session, dict) else {}
    act = act or {}
    if _other_leg(parsed, session, act):
        session = {}  # no drift from this file: the details chart, or none
    drift = session.get("hr_drift")
    seconds = (
        sc.num(session.get("total_timer_time_s")) or sc.num(session.get("total_elapsed_time_s")) or act.get("seconds")
    )
    avg_w, np_w, ascent = (sc.num(session.get(k)) for k in ("avg_power_w", "normalized_power_w", "total_ascent_m"))
    # None when the file has under 60 min of power + heart rate (e.g. no power).
    result = {
        "pct": sc.num(sc.dig(drift, "hr_drift_pct")),
        "basis": "power",
        "steady": effort_steady(
            act.get("sport"),
            act.get("type"),
            sub_sport=session.get("sub_sport"),
            avg_power=avg_w,
            normalized_power=np_w,
            ascent_m=ascent,
            seconds=seconds,
        ),
        "variability_index": sc.rnd(np_w / avg_w, 3) if avg_w and np_w and avg_w > 0 else None,
        "ascent_m_per_h": sc.rnd(ascent / (seconds / 3600)) if ascent is not None and seconds else None,
    }
    _store_drift(client, parse_fit, activity_id, result)
    return result


async def _decoupling_chain(
    client: Any, act: Optional[Dict[str, Any]], started: float, key_mode: bool = False
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any], Optional[Dict[str, Any]]]:
    """-> (source results, debug slims, {"pct", "basis", "steady", "source", ...} or None).

    FIT first (upstream's analysis); the details chart only when the FIT gave
    no drift and the failure was not systemic (rate limit, login, network).
    In key mode the details chart is never called (the Personal API has none):
    it is recorded as skipped whenever it would have been reached.
    """
    results: Dict[str, Dict[str, Any]] = {}
    slims: Dict[str, Any] = {}
    # The id goes into the FIT download path, which upstream does not check: anything but a positive integer
    # counts as no id, like an activity without one.
    activity_id = sc.path_int_id(act.get("id")) if act is not None else None
    if activity_id is None:
        return results, slims, None
    res = await sc.fetch_all(
        {"decoupling_fit": sc.call(_fit_drift, client, activity_id, act)},
        timeout_s=FIT_TIMEOUT_S,
        deadline_s=_left(started),
    )
    results.update(res)
    fit = sc.data_of(res["decoupling_fit"])
    slims["decoupling_fit"] = fit
    if isinstance(fit, dict) and fit.get("pct") is not None:
        return results, slims, dict(fit, source="fit")
    error = res["decoupling_fit"].get("error")
    # fetch_all marks its own timeouts systemic, but a FIT timeout ("timeout
    # after Ns") is more likely a slow parse of a long file than a Garmin
    # problem, so the (deadline-bounded) details call still gets its try.
    if key_mode:
        results["decoupling_details"] = _skip(sc.NOT_WITH_KEY)
        return results, slims, None
    if res["decoupling_fit"].get("systemic") and not str(error).startswith("timeout after"):
        results["decoupling_details"] = _skip(f"decoupling_fit failed: {error}"[:200])
        return results, slims, None
    res = await sc.fetch_all(
        {
            "decoupling_details": sc.call(
                sc.client_method(client, "get_activity_details"), activity_id, maxchart=DETAILS_MAX_CHART, maxpoly=0
            )
        },
        timeout_s=CALL_TIMEOUT_S,
        deadline_s=_left(started),
    )
    results.update(res)
    drift = decoupling_from_details(sc.data_of(res["decoupling_details"]), act)
    slims["decoupling_details"] = drift
    return results, slims, (dict(drift, source="details") if drift else None)


async def _gear_chain(
    client: Any, profile_number: Any, started: float, key_mode: bool = False
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any], Optional[List[Dict[str, Any]]]]:
    """-> (source results, debug slims, parse_gear() items with "stats" or None if the list failed)."""
    results: Dict[str, Dict[str, Any]] = {}
    slims: Dict[str, Any] = {}
    if key_mode:
        results["gear"] = _skip(sc.NOT_WITH_KEY)
        return results, slims, None
    if profile_number is None:
        results["gear"] = _skip("device_last_used gave no profile number")
        return results, slims, None
    res = await sc.fetch_all(
        {"gear": sc.call(sc.client_method(client, "get_gear"), profile_number)},
        timeout_s=CALL_TIMEOUT_S,
        deadline_s=_left(started),
    )
    results.update(res)
    raw = sc.data_of(res["gear"])
    if not isinstance(raw, list):
        return results, slims, None
    items = parse_gear(raw)[:GEAR_STATS_MAX]
    slims["gear"] = {"count": len(raw), "active_shoes_bikes": len(items)}
    if not items:
        return results, slims, []
    calls = {
        f"gear_stats_{i}": sc.call(sc.client_method(client, "get_gear_stats"), item["uuid"])
        for i, item in enumerate(items, 1)
    }
    res = await sc.fetch_all(calls, timeout_s=CALL_TIMEOUT_S, concurrency=4, deadline_s=_left(started))
    results.update(res)
    for i, item in enumerate(items, 1):
        item["stats"] = sc.data_of(res.get(f"gear_stats_{i}"))
        meters = sc.num(sc.dig(item["stats"], "totalDistance"))
        slims[f"gear_stats_{i}"] = {"km": sc.rnd(meters / 1000) if meters is not None else None}
    return results, slims, items
