"""compare_periods: totals, averages and changes between two date ranges, computed on the server.

A chat model asked "how does this week compare with last week?" or "how far did I run this month?" would
otherwise add up activity lists itself, and that arithmetic is where invented numbers come from (eval case
P03: a "+13%" and a "52.9 km" no tool gave). This tool does the sums, so the model only reports them.

Two periods: `period` (start_date..end_date) and `baseline` (compare_start_date..compare_end_date; empty: the
same number of days right before the period). One activity search per period (the same Garmin call as
get_weekly_status, status_common.fetch_all, the same call guard in launch.py), the period's first and alone,
so a login or rate-limit failure stops before the second call.

Rules (RULES_VERSION; fixed, nothing estimated):
- An activity belongs to the day of its LOCAL start (startTimeLocal), as in get_weekly_status; its sport
  group is status_common.sport_group (run, bike, swim, other). Duration is Garmin's "duration", distance its
  "distance", heart rate "averageHR", load "activityTrainingLoad".
- Per sport and in total: sessions, km (1 decimal), hours (2 decimals) and h:mm, the average per session (km
  1 decimal, minutes whole), the longest session (km 1 decimal, minutes whole), the average heart rate
  weighted by duration over the sessions that have one (whole bpm; hr_sessions says how many), and the load
  (whole number) only when every session has one. A run's and a swim's pace (min/km, min/100 m) and a ride's
  speed (km/h, 1 decimal) come from the time and the distance of the sessions that have both (pace_sessions
  says how many): a session with no distance, such as an indoor ride with no speed sensor, counts in the hours
  and not in the pace (rules version 2; version 1 divided all the time by all the distance).
- change = period minus baseline, per metric; pct = change / baseline x 100, rounded to a whole percent the
  way get_weekly_status rounds its change_pct (Python's round, half to even), null when the baseline is 0
  or either value is null. Pace changes are in seconds (negative: faster).
- A period whose activity search failed, or filled its one page (ACTIVITY_LIMIT: Garmin may have cut
  activities), has no totals: every metric is null and the period is listed in "missing". A metric some
  sessions lack (load) is null and listed too; nothing is filled in.
- A field that is there but cannot be read (Garmin changed its type) is never read as 0: a duration, distance
  or heart rate leaves the totals it belongs to null and listed; an activity whose day or sport cannot be read
  leaves its whole period without totals, as a failed search does (garmin_lists).
- A multisport activity (a triathlon, a brick recorded as one) is one activity of sport "other": the list gives its
  whole time and distance, not its legs'. When a period has one, "multisport" counts them and says so.
- Days without an activity are listed (days_without_activity, periods of up to LIST_DAYS days): Garmin has
  no activity on them, which is a rest day or an unrecorded one, never an estimate.
- A day after today is refused (the period has not happened yet), and so are overlapping periods.

Activity names (free text typed in Garmin) never reach the answer: rows carry the start time, sport, Garmin's
type key and the numbers only.

Standard library and this repository's status_common and garmin_lists only, so the tests run without upstream.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import garmin_lists as gl
import mcp2_compat
import status_common as sc

LOG = logging.getLogger("garmin_ext.status")

RULES_VERSION = 2

# Longest period (days); a longer total is get_progress_summary_between_dates' job.
MAX_DAYS = 92
# One page per period; a full page may lack activities, so its totals are not given.
ACTIVITY_LIMIT = 300
# The answer lists the days without an activity and the activities themselves up to these sizes.
LIST_DAYS = 31
LIST_ROWS = 60
CALL_TIMEOUT_S = 30.0
DEADLINE_S = 45.0

SPORTS = ("run", "bike", "swim", "other")
NAMES = ("period", "baseline")
# The metrics `change` compares (diff and pct each).
CHANGE_KEYS = ("sessions", "km", "hours", "avg_km", "avg_min", "longest_km", "longest_min", "avg_hr", "load")
# Garmin's activity type keys (running, road_biking, ...): anything else is not shown.
_TYPE_KEY_RE = re.compile(r"[a-z][a-z0-9_]{0,59}")
CHANGE_BASIS = (
    "period minus baseline; pct = change / baseline x 100, whole percent; pace in seconds, negative is faster"
)


# The amounts a total adds up, by Garmin's key, and the values that are not known when one of them is odd.
_AMOUNTS = {"seconds": "duration", "meters": "distance", "hr": "averageHR"}
_NEEDS = {
    "seconds": ("seconds", "hours", "avg_min", "longest_min", "avg_hr", "pace_s", "speed_kmh"),
    "meters": ("meters", "km", "avg_km", "longest_km", "pace_s", "speed_kmh"),
    "hr": ("avg_hr",),
}
# The values of a block that "missing" names when they are null.
_GAP_KEYS = ("km", "hours", "avg_hr", "load")


# get_progress_summary_between_dates is not in key mode's tool list, so the text does not promise it.
_TOO_LONG = (
    f"each period is at most {MAX_DAYS} days; for a longer total call get_progress_summary_between_dates when it is "
    "in your tool list"
)


def _bad(detail: str) -> sc.BadArgument:
    """A bad argument whose text tool_errors reads back as its own detail (the generic invalid-input row)."""
    return sc.BadArgument(f"Invalid input: {detail}. Fix the arguments and call the tool again.")


def _day(value: Any, name: str) -> Optional[dt.date]:
    if value is None or not str(value).strip():
        return None
    day = sc.strict_date(str(value).strip())
    if day is None:
        raise _bad(f"{name} must be a date written YYYY-MM-DD")
    if not sc.REPORT_DATE_MIN <= day <= sc.REPORT_DATE_MAX:
        raise _bad(f"{name} must be a date written YYYY-MM-DD")
    return day


def _sport(value: Any) -> Optional[str]:
    text = str(value or "").strip().lower()
    if not text or text == "all":
        return None
    if text not in SPORTS:
        raise _bad("sport must be one of run, bike, swim, other, or empty for all sports")
    return text


def _check_span(name: str, start: dt.date, end: dt.date, today: dt.date) -> None:
    if end < start:
        raise _bad(f"{name} must be on or before its end date")
    if (end - start).days + 1 > MAX_DAYS:
        raise _bad(_TOO_LONG)
    if end > today:
        raise _bad(f"a period ends after today ({today.isoformat()}); end each period today or earlier")


def resolve_periods(
    start_date: Any, end_date: Any, compare_start_date: Any, compare_end_date: Any, today: dt.date
) -> Tuple[Tuple[dt.date, dt.date], Tuple[dt.date, dt.date]]:
    """((start, end) of the period, (start, end) of the baseline) from the tool's arguments, or BadArgument.

    end_date empty: today; start_date empty: 6 days before end_date (7 days). The baseline: both compare dates,
    or neither (then the same number of days right before the period). Each period MAX_DAYS days at most,
    ending today or earlier; the two may not overlap.
    """
    end = _day(end_date, "end_date") or today
    start = _day(start_date, "start_date") or end - dt.timedelta(days=6)
    c_start, c_end = _day(compare_start_date, "compare_start_date"), _day(compare_end_date, "compare_end_date")
    if (c_start is None) != (c_end is None):
        raise _bad("give both compare_start_date and compare_end_date, or neither")
    _check_span("start_date", start, end, today)
    if c_start is None or c_end is None:
        # REPORT_DATE_MIN is in year 2 and a period at most MAX_DAYS long: no date arithmetic overflows
        days = (end - start).days + 1
        c_start, c_end = start - dt.timedelta(days=days), start - dt.timedelta(days=1)
    _check_span("compare_start_date", c_start, c_end, today)
    if start <= c_end and c_start <= end:
        raise _bad("the period and the comparison period overlap")
    return (start, end), (c_start, c_end)


# --- activities ---------------------------------------------------------------------------------------------


def parse_activities(raw: Any, tz: Any, start: dt.date, end: dt.date) -> List[Dict[str, Any]]:
    """The activity search list -> [{start, date, sport, type, seconds, meters, hr, load}] of start..end, by
    start time. One item per activityId; an item without a start date is not counted (Garmin always sends
    one). A duration or distance that is there but cannot be read is 0.0 here and named in "odd" (raw_values gives
    no total it belongs to)."""
    if isinstance(raw, dict):
        raw = raw.get("activityList") or raw.get("activities") or []
    out: List[Dict[str, Any]] = []
    seen = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        aid = gl.list_id(item.get("activityId"))
        if aid is not None:
            if aid in seen:
                continue
            seen.add(aid)
        day, started = sc.activity_times(item, tz)
        if day is None or not start <= day <= end:
            continue
        type_key = sc.dig(item, "activityType", "typeKey")
        hr, load = sc.num(item.get("averageHR")), sc.num(item.get("activityTrainingLoad"))
        out.append(
            {
                "start": started.strftime("%Y-%m-%d %H:%M") if started is not None else day.isoformat(),
                "date": day,
                "sport": sc.sport_group(type_key),
                "type": type_key if isinstance(type_key, str) and _TYPE_KEY_RE.fullmatch(type_key) else None,
                "seconds": gl.amount(item.get("duration"))[0],
                "meters": gl.amount(item.get("distance"))[0],
                "hr": hr if hr is not None and 0 < hr <= sc.INT_MAX else None,
                "load": load if load is not None and 0 <= load <= sc.INT_MAX else None,
                "odd": gl.odd_amounts(item, _AMOUNTS),
            }
        )
    return sorted(out, key=lambda a: a["start"])


def _cut(raw: Any) -> bool:
    if isinstance(raw, dict):
        raw = raw.get("activityList") or raw.get("activities") or []
    return isinstance(raw, list) and len(raw) >= ACTIVITY_LIMIT


def _mmss(seconds: Optional[float]) -> Optional[str]:
    if seconds is None:
        return None
    whole = int(round(seconds))
    return f"{whole // 60}:{whole % 60:02d}"


def _pace_s(sport: Optional[str], seconds: float, meters: float) -> Optional[float]:
    """Seconds per km (run) or per 100 m (swim) from a time and a distance; None for other sports or no distance."""
    if meters <= 0 or seconds <= 0:
        return None
    if sport == "run":
        return seconds / (meters / 1000.0)
    if sport == "swim":
        return seconds / (meters / 100.0)
    return None


# A period (or a sport in it) with no session: zeros for the sums and the counts, no average.
_NO_SESSIONS = {
    "sessions": 0,
    "seconds": 0.0,
    "meters": 0.0,
    "km": 0.0,
    "hours": 0.0,
    "hr_sessions": 0,
    "pace_sessions": 0,
    "load": 0,
}


def raw_values(acts: Optional[Sequence[Dict[str, Any]]], sport: Optional[str] = None) -> Dict[str, Any]:
    """The unrounded values of one sport (or of all, sport None) in one period: CHANGE_KEYS, hr_sessions,
    seconds, meters and pace_s (seconds per km or per 100 m) or speed_kmh, both over the pace_sessions sessions
    that have a distance and a duration. acts None or empty: no values."""
    if acts is None:
        return {}
    if not acts:
        return {**_NO_SESSIONS}
    n = len(acts)
    seconds = sum(a["seconds"] for a in acts)
    meters = sum(a["meters"] for a in acts)
    with_hr = [a for a in acts if a["hr"] is not None and a["seconds"] > 0]
    hr_seconds = sum(a["seconds"] for a in with_hr)
    paced = [a for a in acts if a["meters"] > 0 and a["seconds"] > 0]
    paced_s, paced_m = sum(a["seconds"] for a in paced), sum(a["meters"] for a in paced)
    unknown = {key for a in acts for name in a.get("odd") or () for key in _NEEDS[name]}
    values = {
        "sessions": n,
        "seconds": seconds,
        "meters": meters,
        "km": meters / 1000,
        "hours": seconds / 3600,
        "avg_km": meters / 1000 / n,
        "avg_min": seconds / 60 / n,
        "longest_km": max(a["meters"] for a in acts) / 1000,
        "longest_min": max(a["seconds"] for a in acts) / 60,
        "avg_hr": sum(a["hr"] * a["seconds"] for a in with_hr) / hr_seconds if hr_seconds > 0 else None,
        "hr_sessions": len(with_hr),
        "load": sum(a["load"] for a in acts) if all(a["load"] is not None for a in acts) else None,
        "pace_sessions": len(paced),
        "pace_s": _pace_s(sport, paced_s, paced_m),
        "speed_kmh": paced_m / 1000 / (paced_s / 3600) if sport == "bike" and paced else None,
    }
    return {key: None if key in unknown else value for key, value in values.items()}


# Decimals each shown value is rounded to (0: a whole number); the rest are counts.
_NDIGITS = {
    "km": 1,
    "hours": 2,
    "avg_km": 1,
    "avg_min": 0,
    "longest_km": 1,
    "longest_min": 0,
    "avg_hr": 0,
    "load": 0,
    "speed_kmh": 1,
}
_PACE_KEY = {"run": "pace_min_km", "swim": "pace_min_100m", "bike": "speed_kmh"}


def _shown(raw: Mapping[str, Any], key: str) -> Any:
    value = raw.get(key)
    if value is None or key not in _NDIGITS:
        return value
    return sc.rnd(value) if _NDIGITS[key] == 0 else round(value, _NDIGITS[key])


def metrics(raw: Mapping[str, Any], sport: Optional[str] = None) -> Dict[str, Any]:
    """The block of one sport (or of all, sport None) in one period, from raw_values(); every value null when
    the period has no totals, and the averages null for no session."""
    out: Dict[str, Any] = {key: _shown(raw, key) for key in ("sessions", "km", "hours")}
    out["hhmm"] = sc.hours_to_hmm(raw.get("hours"))
    for key in ("avg_km", "avg_min", "longest_km", "longest_min", "avg_hr", "hr_sessions", "load"):
        out[key] = _shown(raw, key)
    pace_key = _PACE_KEY.get(sport or "")
    if pace_key:
        out["pace_sessions"] = raw.get("pace_sessions")
    if pace_key == "speed_kmh":
        out[pace_key] = _shown(raw, "speed_kmh")
    elif pace_key:
        out[pace_key] = _mmss(raw.get("pace_s"))
    return out


def _change(key: str, now: Mapping[str, Any], before: Mapping[str, Any]) -> Dict[str, Any]:
    """{diff, pct}: diff of the two values as shown (so it is the difference of the numbers the answer gives),
    pct of the unrounded values (as get_weekly_status's change_pct), whole, null on a baseline of 0."""
    shown_a, shown_b = _shown(now, key), _shown(before, key)
    if shown_a is None or shown_b is None:
        return {"diff": None, "pct": None}
    digits = _NDIGITS.get(key, 0)
    diff = sc.rnd(shown_a - shown_b) if digits == 0 else round(shown_a - shown_b, digits)
    raw_a, raw_b = now[key], before[key]
    return {"diff": diff, "pct": sc.rnd((raw_a - raw_b) / raw_b * 100) if raw_b else None}


def change(now: Mapping[str, Any], before: Mapping[str, Any], sport: Optional[str]) -> Dict[str, Any]:
    """period minus baseline (raw_values of each) for CHANGE_KEYS, and a run's or swim's pace change in whole
    seconds (pace_sec_per_km, pace_sec_per_100m; negative: faster) or a ride's speed change."""
    out: Dict[str, Any] = {key: _change(key, now, before) for key in CHANGE_KEYS}
    if sport in ("run", "swim"):
        a, b = sc.rnd(now.get("pace_s")), sc.rnd(before.get("pace_s"))
        out["pace_sec_per_km" if sport == "run" else "pace_sec_per_100m"] = (
            a - b if a is not None and b is not None else None
        )
    elif sport == "bike":
        out["speed_kmh"] = _change("speed_kmh", now, before)
    return out


def period_block(
    name: str,
    span: Tuple[dt.date, dt.date],
    acts: Optional[List[Dict[str, Any]]],
    raws: Mapping[str, Mapping[str, Any]],
    sports: Sequence[str],
    sport: Optional[str],
) -> Tuple[Dict[str, Any], List[str]]:
    """One period's block and its missing paths; raws: raw_values() by "total" and sport."""
    start, end = span
    days = (end - start).days + 1
    missing: List[str] = []
    block: Dict[str, Any] = {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "days": days,
        "complete": acts is not None,
    }
    if acts is None:
        missing.append(name)
    else:
        active = {a["date"] for a in acts}
        block["active_days"] = len(active)
        if days <= LIST_DAYS:
            block["days_without_activity"] = [
                (start + dt.timedelta(days=i)).isoformat()
                for i in range(days)
                if start + dt.timedelta(days=i) not in active
            ]
    if sport is None:
        block["total"] = metrics(raws["total"])
    block["by_sport"] = {g: metrics(raws[g], g) for g in sports}
    if acts is not None:
        blocks = [("total", block["total"])] if sport is None else []
        blocks += [(f"by_sport.{g}", values) for g, values in block["by_sport"].items()]
        for path, values in blocks:
            missing += [f"{name}.{path}.{key}" for key in _GAP_KEYS if values["sessions"] and values[key] is None]
        if len(acts) <= LIST_ROWS:
            block["activities"] = [
                {
                    "start": a["start"],
                    "sport": a["sport"],
                    "type": a["type"],
                    "km": None if "meters" in a["odd"] else round(a["meters"] / 1000, 2),
                    "min": None if "seconds" in a["odd"] else round(a["seconds"] / 60, 1),
                    "avg_hr": sc.rnd(a["hr"]),
                    "load": sc.rnd(a["load"]),
                }
                for a in acts
            ]
    return block, missing


# --- the answer ---------------------------------------------------------------------------------------------


def _search(client: Any, span: Tuple[dt.date, dt.date]) -> sc.Call:
    params = {
        "startDate": span[0].isoformat(),
        "endDate": span[1].isoformat(),
        "start": "0",
        "limit": str(ACTIVITY_LIMIT),
    }
    return sc.call(sc.activities_call(client), params=params)


def comparison_from(
    results: Dict[str, Dict[str, Any]], spans: Dict[str, Tuple[dt.date, dt.date]], zone: Any, sport: Optional[str]
) -> Dict[str, Any]:
    """The comparison (no generated_at, tz or sources) from fetch_all's results by period name."""
    acts: Dict[str, Optional[List[Dict[str, Any]]]] = {}
    for name in NAMES:
        res = results.get(name) or {}
        raw = sc.data_of(res)
        ok = bool(res.get("ok")) and not _cut(raw) and gl.readable_activities(raw, zone, LOG)
        acts[name] = parse_activities(raw, zone, *spans[name]) if ok else None
    multisport = {name: sum(sc.is_multisport_type(a["type"]) for a in acts[name] or []) for name in NAMES}
    if sport is not None:
        sports: Sequence[str] = (sport,)
        acts = {k: (None if v is None else [a for a in v if a["sport"] == sport]) for k, v in acts.items()}
    else:
        present = {a["sport"] for v in acts.values() for a in v or []}
        sports = [g for g in SPORTS if g in present]
    raws: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for name in NAMES:
        group = acts[name]
        raws[name] = {
            g: raw_values(None if group is None else [a for a in group if a["sport"] == g], g) for g in sports
        }
        raws[name]["total"] = raw_values(group)
    out: Dict[str, Any] = {"sport": sport or "all"}
    missing: List[str] = []
    for name in NAMES:
        block, gaps = period_block(name, spans[name], acts[name], raws[name], sports, sport)
        out[name] = block
        missing += gaps
    ch: Dict[str, Any] = {}
    if sport is None:
        ch["total"] = change(raws["period"]["total"], raws["baseline"]["total"], None)
    ch["by_sport"] = {g: change(raws["period"][g], raws["baseline"][g], g) for g in sports}
    ch["basis"] = CHANGE_BASIS
    out["change"] = ch
    out["missing"] = missing
    if any(multisport.values()):
        out["multisport"] = {**multisport, "note_en": sc.MULTISPORT_NOTE_EN}
    return out


async def build_comparison(
    client: Any,
    start_date: str = "",
    end_date: str = "",
    compare_start_date: str = "",
    compare_end_date: str = "",
    sport: str = "",
    *,
    tz: Optional[str] = None,
    now: Optional[dt.datetime] = None,
) -> Dict[str, Any]:
    """The comparison dict. Raises BadArgument for bad arguments (and an unset REPORT_TZ) and SystemicFailure
    when the period's search fails systemically (login, rate limit, network, stall: the baseline's is not
    sent). Any other failure leaves that period without totals ("missing")."""
    wanted = _sport(sport)
    zone = sc.zone(tz)
    current = sc.local_now(zone, now)
    period, baseline = resolve_periods(start_date, end_date, compare_start_date, compare_end_date, current.date())
    spans = {"period": period, "baseline": baseline}
    results = await sc.fetch_all(
        {name: _search(client, spans[name]) for name in NAMES},
        first="period",
        timeout_s=CALL_TIMEOUT_S,
        deadline_s=DEADLINE_S,
    )
    failed = sc.systemic_failure(results, "period")
    if failed:
        raise sc.SystemicFailure(failed)
    out: Dict[str, Any] = {
        "kind": "period_comparison",
        "rules_version": RULES_VERSION,
        "generated_at": current.replace(microsecond=0).isoformat(),
        "tz": str(zone.key),
    }
    out.update(comparison_from(results, spans, zone, wanted))
    out["sources"] = sc.source_meta(results)
    return out


# --- MCP tool -----------------------------------------------------------------------------------------------


def register_tools(app: Any, get_client: Callable[[], Any]) -> Any:
    """Register compare_periods on upstream's (filtered) app; get_client returns the Garmin client at call
    time. The activity search is the same in key mode, so the tool is the same there."""

    @app.tool()
    @mcp2_compat.server_loop
    async def compare_periods(
        start_date: str = "",
        end_date: str = "",
        compare_start_date: str = "",
        compare_end_date: str = "",
        sport: str = "",
    ) -> str:
        """Totals, averages and changes of training between two date ranges, computed on the server.

        Per sport and in total: sessions, km, hours, average and longest session, average HR, load, pace
        (run, swim) or speed (bike) over the sessions that have a distance (pace_sessions), and change =
        period minus baseline (diff, whole pct). Use it for any
        sum, average or percent change of activities; report its numbers, never your own arithmetic. A
        period listed in "missing" has no totals: say so. Each period up to 92 days, ending today or earlier.

        Args:
            start_date: First day of the period, YYYY-MM-DD. Empty = 6 days before end_date.
            end_date: Last day of the period, YYYY-MM-DD. Empty = today.
            compare_start_date: First day of the baseline. Empty (with compare_end_date) = the same number
                of days right before the period; a week so far against last week needs last week's dates.
            compare_end_date: Last day of the baseline.
            sport: run, bike, swim or other; empty = every sport.
        """
        # Only a bad argument and a failed first call answer as text here; anything else is a bug for
        # launch.py's tool-error wrapper (traceback logged under a ref, a fixed text for the client).
        try:
            result = await build_comparison(
                get_client(), start_date, end_date, compare_start_date, compare_end_date, sport
            )
        except (sc.BadArgument, sc.SystemicFailure) as exc:
            return f"Error: {exc}"
        return sc.compact_json(result)

    return app
