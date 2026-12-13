"""analyze_activity: one activity's intervals, sets and swim lengths, computed on the server.

"How was today's swim?" or "did I hit my intervals?" would otherwise send a chat model through a large splits
answer, where it counts lengths and averages laps itself. This tool does that arithmetic with fixed rules
(ANALYSIS_RULES_VERSION) and answers small: the model only explains. Read-only: Garmin reads only, and the daily
rules are untouched. Stateless by default: the database is read only with ACTIVITY_FEEDBACK=on and written only
with ANALYSIS_STORE=on (both below).

Garmin calls (each through status_common.fetch_all, under launch.py's call guard): the activity first, alone, so
a login or rate-limit failure stops there; then in parallel the laps (full mode: Garmin's splits; key mode: the
activity's own FIT file, analyze_fit), the calendar of the activity's day (full mode), the sport's threshold, and
the context (at most 3 calls: last night's sleep, readiness in full mode, the day before's activities); last the
planned workout's steps, when the calendar links one.

Rules (fixed; every value used is in "thresholds_used", a value Garmin did not give is null and listed in
"missing" with its reason, never estimated):

Workout link. The calendar entry of the activity's local day whose associatedActivityId is this activity; else
the one entry of the same sport that day with no activity linked (two or more: no link, listed). Laps meet steps
by the step number Garmin puts on each lap (wktStepIndex; daily_status.step_index_maps, the ordering that places
more laps), else by order when the laps and the steps run in step (Zwift writes one lap per block): as many laps
as steps run (a last lap under step_order_tail_lap_max_s may be extra), and at least step_order_min_share of the
timed or measured steps within step_order_tolerance_pct (or step_order_tolerance_s) of their lap. In key mode the
FIT file's own workout steps, by the lap's step number.

Intervals (runs, rides and other sports). A rep is a lap whose step is not a warm-up, cool-down, recovery or rest.
Its target is the step's own range (daily_status.step_ranges, primary target first): watts (a % FTP range times
the FTP), speed for pace, bpm for heart rate; a zone number or a % max HR range is no target here. Actual: the
lap's average power, moving speed or heart rate, as the target. pct = actual / target midpoint x 100 (whole); band:
in_range inside Garmin's own range, near outside by at most band_near_pct of the midpoint, else off. Avg and max
HR per rep. Without a link: laps of at least min_lap_s split into work and easy by the lap metric (power on a ride
with power, else speed) at the largest gap between two groups (Otsu), only when the work group's mean is at least
unlinked_split_ratio times the easy group's; else every lap is work. Every rep of an unlinked activity has a null
target (never invented) and its set gets no pct or band.

Sets. Consecutive reps (easy laps between them allowed) with the same target and a duration or distance within
similar_rep_pct of the first rep's (a ride: duration only) form a set (2 reps or more). Per set: mean, spread (max - min), fade = first
minus last as a percent of the first (positive: the last rep was lower in power or slower) and HR drift = last
rep's avg HR minus the first's.

Swims (pool). Each length is rest (no distance: an idle length), drill (Garmin's stroke type is drill: the
athlete's Drill Log; never inferred), or else normal or fins_suspected. Per stroke, the reference is the median
speed and median strokes of its active, non-drill lengths with more than kick_strokes_max strokes, when there are
at least median_min_lengths of them (else no fins check for that stroke, listed). A length is
length_error_suspected (Garmin missed or added a turn) at length_error_fast_ratio x the median speed or more, or
at length_error_slow_ratio or less with length_error_strokes_ratio x the median strokes or more; kick_suspected
with kick_strokes_max strokes or fewer. Both stay "normal" but count in no statistic. fins_suspected: speed at
least fins_speed_ratio x the median AND strokes at most fins_strokes_ratio x the median; in a set (a run of laps
of one distance, rests under swim_set_rest_max_s) that holds fins_set_min_strict such lengths, also a length
passing the speed test with strokes at most fins_set_strokes_ratio x the median. Always "suspected": a guess
from speed and strokes. Normal lengths only: median time and strokes per 25 m (the pool length normalised:
x 25 / pool metres, 25 yd pools too), SWOLF per 25 m (time + strokes), the best 25, 50 and 100 m from
consecutive normal lengths of one lap (scaled to the distance when the pool does not divide it). A swim's HR
from the wrist (no strap in the FIT file; not known in full mode, so assumed) carries the flag
wrist_hr_in_water_low_confidence.

Thresholds. A ride: Garmin's cycling FTP; a run: Garmin's lactate threshold pace and HR; a pool swim: the swim
threshold pace plan_swim.estimate_threshold gives from the pool swims of the 8 weeks to the activity (that
estimate uses whole-swim pace, so lengths with fins count in it). Each with its date and source.

Context. Last night's sleep (the night filed under the activity's day), the morning's readiness (full mode), and
the day before's activities and load.

concise: totals, set rows (at most concise_sets_max), the blocks, flags and missing, about 1,500 tokens at most.
detailed adds every rep, or every length of a swim (at most detailed_rows_max rows, then the fins_suspected
lengths past them). Every length row and swim.fins_suspected entry carries n, the length's number in the swim (1
= the first, rest lengths counted): log_feedback's lengths_override "length". A set gives first_lap and
last_lap. The pool length is in metres in both modes; in a yard pool (YARD_POOLS_M) a swim set's rep is named in
yards.

Names, notes and descriptions typed in Garmin never reach the answer; only numbers, type keys and dates do.

How it felt (ACTIVITY_FEEDBACK=on, full mode, only when log_feedback holds a record for this activity; with the
switch off or no record the answer is byte for byte the one above). The athlete's lengths_override wins per
length (its "length" is the length number n: 1 = the first length, rest lengths counted); a length with no
distance takes only "rest". The rules run first, then the declared classes replace theirs. Equipment with fins
turns every fins_suspected length into a declared "fins" length; equipment logged without fins turns them into
normal lengths; an equipment list given empty ([]) declares no equipment and turns them into normal lengths too
(note "Declared: no equipment"); equipment never given (None) declares nothing. The normal-length statistics then
use these classes.
The answer gains a "feedback" block: rpe, sRPE, equipment, the athlete's usual rpe (the median of their earlier
records of the same sport and intensity band, at most felt_harder_records_max of the felt_harder_days days before
the activity's day, this activity left out) and felt_harder_than_usual: true when there are at least
felt_harder_min_records of them and rpe >= that median + felt_harder_rpe_over_median. A wellness note for the
athlete; it feeds no other rule and never get_daily_status.

Stored analyses (ANALYSIS_STORE=on): this module wires itself into analysis_store at import (set_analyzer):
analyze_for_store() is the worker's analysis, extract_from() the compact numeric extract and derive() the stored
answer from an extract alone (stored_view(): the parts an extract holds, cleaned to numbers and code words). The
tool stores derive(extract) after it built its answer (analysis_tools.after_analysis); the answer never changes.
trend_numbers() gives get_metric_trend's swim and set numbers by these same rules.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import datetime as dt
import logging
import math
import os
import re
import statistics
import sys
import threading
import time
from typing import Any, Callable, Coroutine, Dict, List, Mapping, Optional, Sequence, Tuple

import analysis_store
import daily_status as ds
import mcp2_compat
import status_common as sc

LOG = logging.getLogger("garmin_ext.analyze")

ANALYSIS_RULES_VERSION = 1

RULES: Dict[str, Any] = {
    "band_near_pct": 5.0,
    "min_lap_s": 10.0,
    "unlinked_split_ratio": 1.25,
    "similar_rep_pct": 10.0,
    "step_order_tolerance_pct": 15.0,
    "step_order_tolerance_s": 5.0,
    "step_order_min_share": 0.8,
    "step_order_tail_lap_max_s": 60.0,
    "swim_set_rest_max_s": 180.0,
    "median_min_lengths": 8,
    "kick_strokes_max": 2,
    "fins_speed_ratio": 1.3,
    "fins_strokes_ratio": 0.70,
    "fins_set_strokes_ratio": 0.75,
    "fins_set_min_strict": 2,
    "length_error_fast_ratio": 1.9,
    "length_error_slow_ratio": 0.55,
    "length_error_strokes_ratio": 1.6,
    "concise_sets_max": 12,
    "detailed_rows_max": 300,
    # How it felt (ACTIVITY_FEEDBACK=on): the usual-effort check.
    "felt_harder_days": 180,
    "felt_harder_records_max": 50,
    "felt_harder_min_records": 5,
    "felt_harder_rpe_over_median": 2,
}
# The rules each kind of answer reports in thresholds_used.
_RULES_INTERVALS = ("band_near_pct", "min_lap_s", "unlinked_split_ratio", "similar_rep_pct")
_RULES_SWIM = (
    "swim_set_rest_max_s",
    "median_min_lengths",
    "kick_strokes_max",
    "fins_speed_ratio",
    "fins_strokes_ratio",
    "fins_set_strokes_ratio",
    "fins_set_min_strict",
    "length_error_fast_ratio",
    "length_error_slow_ratio",
    "length_error_strokes_ratio",
)
_RULES_FEEL = ("felt_harder_days", "felt_harder_records_max", "felt_harder_min_records", "felt_harder_rpe_over_median")
_RULES_STEP_ORDER = (
    "step_order_tolerance_pct",
    "step_order_tolerance_s",
    "step_order_min_share",
    "step_order_tail_lap_max_s",
)
FORMATS = ("concise", "detailed")
# A concise answer stays under this many tokens (the tests count len(json) / CHARS_PER_TOKEN).
CONCISE_MAX_TOKENS = 1500
CHARS_PER_TOKEN = 3.0
CALL_TIMEOUT_S = 30.0
DEADLINE_S = 45.0
SWIM_HISTORY_WEEKS = 8
# Key mode: the activity's FIT file is read in a worker thread (never on the server's event loop), for at most
# FIT_PARSE_S seconds (analyze_fit stops itself then), and at most FIT_PARSES_MAX files at a time; a call past
# that answers without laps (security review M2).
FIT_PARSE_S = 20.0
FIT_PARSES_MAX = 2
_FIT_SLOTS = threading.BoundedSemaphore(FIT_PARSES_MAX)
# The history worker (store_only) waits up to FIT_SLOT_WAIT_S for a slot, checking every FIT_SLOT_POLL_S; still
# none, the job goes back to the queue for FIT_BUSY_DEFER_S without using an attempt (jobqueue.Defer, group
# FIT_BUSY_GROUP): busy slots say nothing about the activity, so they never fail it for good.
FIT_SLOT_WAIT_S = FIT_PARSE_S + 5.0
FIT_SLOT_POLL_S = 0.25
FIT_BUSY_DEFER_S = 60.0
FIT_BUSY_GROUP = "fit_busy"
FIT_BUSY_TEXT = "other activity files are being read; try again in a minute"
# Garmin has no activity with that id: the fixed "No data:" answer (no id, no Garmin text). tool_errors reads it as
# no_data too, and the history worker fails such a job for good (analysis_jobs: sc.NoData).
NO_ACTIVITY_TEXT = (
    "No data: Garmin has no activity with this id. Check the id (ids come from get_activities or "
    "get_activities_by_date); repeating the same call will not help."
)
_EASY = frozenset(("warmup", "cooldown", "recovery", "recover", "rest"))
_GARMIN_EASY_INTENSITY = frozenset(("warmup", "cooldown", "recovery", "rest"))
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_TYPE_KEY_RE = re.compile(r"[a-z][a-z0-9_]{0,59}")
_STROKES = frozenset(("freestyle", "backstroke", "breaststroke", "butterfly", "drill", "mixed", "im"))
BEST_DISTANCES_M = (25, 50, 100)
# The swim best efforts get_metric_trend keeps (analysis_trend.EFFORTS["swim"]), by best_normal_s.
TREND_SWIM_EFFORTS_M = (100, 400)
# The swim block lists at most this many fins_suspected lengths (lengths.fins_suspected counts them all).
FINS_LISTED = 10

Missing = List[Dict[str, str]]


def _bad(detail: str) -> sc.BadArgument:
    return sc.BadArgument(f"Invalid input: {detail}. Fix the arguments and call the tool again.")


def _miss(missing: Missing, field: str, reason: str) -> None:
    if not any(m["field"] == field for m in missing):
        missing.append({"field": field, "reason": reason})


def _pos(value: Any) -> Optional[float]:
    v = sc.num(value)
    return float(v) if v is not None and v > 0 else None


def _nonneg(value: Any) -> Optional[float]:
    """A number of 0 or more (an ascent of 0 m is a real 0, not unknown), else None."""
    v = sc.num(value)
    return float(v) if v is not None and v >= 0 and math.isfinite(v) else None


def _load(value: Any) -> Optional[float]:
    """A training load: 0 is a load (a short easy activity), a negative or missing one is not."""
    v = sc.num(value)
    return float(v) if v is not None and v >= 0 else None


def _r(value: Optional[float], nd: int = 0) -> Any:
    return None if value is None else sc.rnd(value, nd)


def _pace(speed: Optional[float], per_m: float) -> Optional[str]:
    """m/s -> "m:ss" per `per_m` metres."""
    if speed is None or speed <= 0:
        return None
    seconds = int(round(per_m / speed))
    return f"{seconds // 60}:{seconds % 60:02d}"


def _date10(value: Any) -> Optional[str]:
    text = str(value or "")[:10]
    return text if _DATE_RE.fullmatch(text) else None


# --- the activity and its laps --------------------------------------------------------------------------------


def activity_facts(raw: Any) -> Dict[str, Any]:
    """Type key, sport, local date and start, and the totals from get_activity's answer. No name or note."""
    a: Dict[str, Any] = raw if isinstance(raw, dict) else {}
    summary = a.get("summaryDTO")
    s: Dict[str, Any] = summary if isinstance(summary, dict) else a
    key = str(sc.dig(a, "activityTypeDTO", "typeKey") or sc.dig(a, "activityType", "typeKey") or "").lower()
    key = key if _TYPE_KEY_RE.fullmatch(key) else "other"
    start = str(s.get("startTimeLocal") or a.get("startTimeLocal") or "")
    day = _date10(start)
    clock = start[11:16] if day and re.fullmatch(r"\d{2}:\d{2}", start[11:16]) else None
    sport = sc.sport_group(key)
    meters = _pos(s.get("distance"))
    duration, moving = _pos(s.get("duration")), _pos(s.get("movingDuration"))
    totals: Dict[str, Any] = {
        "duration_min": _r(duration / 60.0 if duration else None, 1),
        "moving_min": _r(moving / 60.0 if moving else None, 1),
        ("distance_m" if sport == "swim" else "distance_km"): (
            _r(meters) if sport == "swim" else _r(meters / 1000.0 if meters else None, 2)
        ),
        "avg_hr": _r(_pos(s.get("averageHR"))),
        "max_hr": _r(_pos(s.get("maxHR"))),
        "load": _r(_pos(s.get("activityTrainingLoad")), 1),
    }
    if sport == "bike":
        totals["avg_power"] = _r(_pos(s.get("averagePower")))
        totals["np"] = _r(_pos(s.get("normalizedPower")))
    return {
        "type": key,
        "sport": sport,
        "pool": sport == "swim" and "open_water" not in key,
        "date": day,
        "start_local": clock,
        "totals": totals,
        "workout_id": sc.path_int_id(sc.dig(a, "metadataDTO", "associatedWorkoutId")),
    }


def _length_from_splits(raw: Mapping[str, Any], n: int) -> Dict[str, Any]:
    meters = sc.num(raw.get("distance"))
    stroke = str(raw.get("swimStroke") or "").lower() or None
    active = meters is not None and meters > 0
    return {
        "n": n,
        "seconds": _pos(raw.get("duration")),
        "meters": meters if active else 0.0,
        "strokes": sc.num(raw.get("totalNumberOfStrokes")) if active else None,
        "stroke": stroke if active and stroke in _STROKES else None,
        "active": active,
        "hr": _pos(raw.get("averageHR")),
    }


def laps_from_splits(raw: Any) -> Optional[List[Dict[str, Any]]]:
    """Garmin's splits answer (lapDTOs) -> laps, in lap order; None when it has no lap list."""
    items = raw.get("lapDTOs") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return None
    laps = []
    count = 0
    for i, lap in enumerate(x for x in items if isinstance(x, dict)):
        index = sc.num(lap.get("wktStepIndex"))
        lengths = []
        for length in lap.get("lengthDTOs") or []:
            if isinstance(length, dict):
                count += 1
                lengths.append(_length_from_splits(length, count))
        laps.append(
            {
                "n": i + 1,
                "seconds": _pos(lap.get("duration")),
                "meters": sc.num(lap.get("distance")),
                "speed": _pos(lap.get("averageMovingSpeed")) or _pos(lap.get("averageSpeed")),
                "power": _pos(lap.get("averagePower")),
                "hr": _pos(lap.get("averageHR")),
                "hr_max": _pos(lap.get("maxHR")),
                "step_index": int(index) if index is not None and index >= 0 and index == int(index) else None,
                "intensity": str(lap.get("intensityType") or "").lower() or None,
                "lengths": lengths,
            }
        )
    return laps


# --- laps and workout steps -----------------------------------------------------------------------------------


def _agrees(lap: Mapping[str, Any], step: Mapping[str, Any]) -> Optional[bool]:
    """Whether a lap's duration or distance fits its step's end condition; None when the step has none."""
    end, value = step.get("end_condition"), sc.num(step.get("end_condition_value"))
    actual = lap.get("seconds") if end == "time" else lap.get("meters") if end == "distance" else None
    if value is None or value <= 0 or actual is None:
        return None
    margin = max(
        float(RULES["step_order_tolerance_s"]) if end == "time" else 0.0,
        value * RULES["step_order_tolerance_pct"] / 100.0,
    )
    return bool(abs(float(actual) - value) <= margin)


def match_steps(
    laps: Sequence[Mapping[str, Any]],
    curated: Optional[Dict[str, Any]] = None,
    fit_steps: Optional[Sequence[Dict[str, Any]]] = None,
) -> Tuple[List[Optional[Dict[str, Any]]], Optional[str]]:
    """(the step of each lap or None, how: "step_index", "lap_order" or None when they do not meet)."""
    none: List[Optional[Dict[str, Any]]] = [None] * len(laps)
    indexed = [lap.get("step_index") for lap in laps]
    if fit_steps:
        if any(i is not None for i in indexed):
            steps = [fit_steps[i] if i is not None and i < len(fit_steps) else None for i in indexed]
            steps = [s if s is not None and s.get("type") != "repeat" else None for s in steps]
            if sum(s is not None for s in steps) >= RULES["step_order_min_share"] * len(laps):
                return steps, "step_index"
        return none, None
    if curated is None:
        return none, None
    if any(i is not None for i in indexed):
        best: Tuple[int, int, List[Optional[Dict[str, Any]]]] = (-1, -1, none)
        for name in ("fit", "garmin"):  # fit first: it wins a tie
            table = ds.step_index_maps(curated)[name]
            steps = [table.get(i) if i is not None else None for i in indexed]
            placed = sum(s is not None for s in steps)
            fits = sum(1 for lap, s in zip(laps, steps) if s is not None and _agrees(lap, s))
            if (placed, fits) > best[:2]:
                best = (placed, fits, steps)
        if best[0] >= RULES["step_order_min_share"] * len(laps):
            return best[2], "step_index"
        return none, None
    run = ds.executed_steps(curated)
    if not run:
        return none, None
    body = list(laps)
    if len(body) == len(run) + 1 and (body[-1].get("seconds") or 0) <= RULES["step_order_tail_lap_max_s"]:
        body = body[:-1]
    if len(body) != len(run):
        return none, None
    checks = [_agrees(lap, step) for lap, step in zip(body, run)]
    known = [c for c in checks if c is not None]
    if not known or sum(known) < RULES["step_order_min_share"] * len(known):
        return none, None
    return list(run) + [None] * (len(laps) - len(run)), "lap_order"


# --- intervals --------------------------------------------------------------------------------------------------


def rep_target(
    step: Mapping[str, Any], sport: str, ftp: Optional[float]
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """(target {kind, low, high, mid} in the lap metric's unit, or None; why there is none)."""
    for label, kind, _mid, unit in ds.step_ranges(dict(step)):
        low, high = ds.step_range_bounds(dict(step), label)
        if low is None or high is None:
            continue
        if kind == "power":
            if unit == "percent":
                if ftp is None:
                    return None, "the target is in % FTP and Garmin gave no FTP"
                low, high = low * ftp / 100.0, high * ftp / 100.0
            return {"kind": "power", "low": low, "high": high}, None
        if kind == "pace":
            return {"kind": "speed", "low": low, "high": high}, None
        if kind == "HR":
            if unit == "percent":
                return None, "the target is in % of max HR"
            return {"kind": "hr", "low": low, "high": high}, None
    return None, "the step has no target range (no target, or a zone number)"


def _metric_of(lap: Mapping[str, Any], kind: str) -> Optional[float]:
    return {"power": lap.get("power"), "speed": lap.get("speed"), "hr": lap.get("hr")}.get(kind)


def band(actual: float, low: float, high: float) -> str:
    if low <= actual <= high:
        return "in_range"
    margin = (low + high) / 2.0 * RULES["band_near_pct"] / 100.0
    return "near" if low - margin <= actual <= high + margin else "off"


def _otsu_split(values: Sequence[float]) -> Optional[float]:
    """The cut between two groups of values with the largest between-group variance, or None."""
    xs = sorted(values)
    if len(xs) < 2:
        return None
    best, cut = -1.0, None
    for i in range(1, len(xs)):
        lo, hi = xs[:i], xs[i:]
        m0, m1 = math.fsum(lo) / len(lo), math.fsum(hi) / len(hi)
        score = len(lo) * len(hi) * (m1 - m0) ** 2
        if score > best and xs[i] > xs[i - 1]:
            best, cut = score, (xs[i - 1] + xs[i]) / 2.0
    return cut


def _similar(a: Optional[float], b: Optional[float]) -> bool:
    if a is None or b is None or a <= 0 or b <= 0:
        return False
    return bool(abs(a - b) <= max(a, b) * RULES["similar_rep_pct"] / 100.0)


def _same_shape(first: Mapping[str, Any], lap: Mapping[str, Any], sport: str) -> bool:
    """Similar duration, or (not a ride: a ride's distance follows its speed) similar distance."""
    if _similar(first.get("seconds"), lap.get("seconds")):
        return True
    return sport != "bike" and _similar(first.get("meters"), lap.get("meters"))


def _unlinked_kind(laps: Sequence[Mapping[str, Any]], sport: str) -> str:
    if sport == "bike" and any(lap.get("power") for lap in laps):
        return "power"
    return "speed"


def work_laps(laps: Sequence[Mapping[str, Any]], kind: str) -> List[bool]:
    """Which laps of an unlinked activity are work (the rule in the module docstring)."""
    usable = [
        (i, _metric_of(lap, kind))
        for i, lap in enumerate(laps)
        if (lap.get("seconds") or 0) >= RULES["min_lap_s"] and _metric_of(lap, kind)
    ]
    work = [False] * len(laps)
    values = [v for _, v in usable if v is not None]
    cut = _otsu_split(values)
    if cut is not None:
        hi = [v for v in values if v > cut]
        lo = [v for v in values if v <= cut]
        if lo and hi and (math.fsum(hi) / len(hi)) >= RULES["unlinked_split_ratio"] * (math.fsum(lo) / len(lo)):
            for i, v in usable:
                work[i] = v is not None and v > cut
            return work
    for i, _ in usable:
        work[i] = True
    return work


def _group_sets(reps: List[Dict[str, Any]], laps: Sequence[Mapping[str, Any]], sport: str) -> None:
    """Number the sets of consecutive similar reps in place (rep["set"]; None for a rep alone)."""
    by_n = {lap["n"]: lap for lap in laps}
    groups: List[List[Dict[str, Any]]] = []
    for rep in reps:
        if groups:
            first = groups[-1][0]
            same_target = (first["target"] or {}).get("low") == (rep["target"] or {}).get("low") and (
                first["target"] or {}
            ).get("high") == (rep["target"] or {}).get("high")
            if same_target and _same_shape(by_n[first["lap"]], by_n[rep["lap"]], sport):
                groups[-1].append(rep)
                continue
        groups.append([rep])
    number = 0
    for group in groups:
        if len(group) >= 2:
            number += 1
        for rep in group:
            rep["set"] = number if len(group) >= 2 else None


def _rep_label(lap: Mapping[str, Any], step: Optional[Mapping[str, Any]], sport: str) -> str:
    end = (step or {}).get("end_condition")
    value = sc.num((step or {}).get("end_condition_value"))
    if end == "distance" and value:
        return f"{int(round(value))} m"
    if end == "time" and value:
        return f"{int(round(value))} s"
    if sport in ("run", "swim") and lap.get("meters"):
        return f"{int(round(float(lap['meters'])))} m"
    return f"{int(round(float(lap.get('seconds') or 0)))} s"


def _show(value: Optional[float], kind: str, sport: str) -> Any:
    """A lap metric as the answer shows it: watts, bpm, pace m:ss (run per km, swim per 100 m), ride km/h."""
    if value is None:
        return None
    if kind == "speed":
        if sport == "bike":
            return round(value * 3.6, 1)
        return _pace(value, 100.0 if sport == "swim" else 1000.0)
    return int(round(value))


def unit_of(kind: str, sport: str) -> str:
    if kind == "speed":
        return {"bike": "km/h", "swim": "min/100m"}.get(sport, "min/km")
    return {"power": "W", "hr": "bpm"}[kind]


def intervals(
    laps: Sequence[Dict[str, Any]],
    steps: Sequence[Optional[Dict[str, Any]]],
    sport: str,
    ftp: Optional[float],
    linked: bool,
    missing: Missing,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """(reps, sets) of a run, ride or other activity (the rules in the module docstring)."""
    reps: List[Dict[str, Any]] = []
    no_target: Dict[str, List[int]] = {}
    if linked:
        for lap, step in zip(laps, steps):
            if step is None or str(step.get("type") or "").lower() in _EASY:
                continue
            target: Optional[Dict[str, Any]]
            why: Optional[str]
            if "_resolved" in step:  # derive(): the target as the extract stored it
                target, why = step["_resolved"], "the step has no target range"
            else:
                target, why = rep_target(step, sport, ftp)
            kind = target["kind"] if target else _unlinked_kind(laps, sport)
            rep = _rep_row(lap, step, target, kind, sport)
            if target is None:
                no_target.setdefault(why or "no target", []).append(lap["n"])
            reps.append(rep)
    else:
        kind = _unlinked_kind(laps, sport)
        intensities = {lap.get("intensity") for lap in laps}
        if len(intensities - {None}) > 1:
            work = [str(lap.get("intensity") or "") not in _GARMIN_EASY_INTENSITY for lap in laps]
        else:
            work = work_laps(laps, kind)
        for lap, is_work in zip(laps, work):
            if is_work:
                reps.append(_rep_row(lap, None, None, kind, sport))
        if reps:
            _miss(missing, "reps.target", "no planned workout is linked to this activity, so no rep has a target")
    if no_target:
        _miss(missing, "reps.target", "; ".join(f"{_laps_text(n)}: {why}" for why, n in no_target.items()))
    no_actual = [rep["lap"] for rep in reps if rep["actual"] is None]
    if no_actual:
        _miss(missing, "reps.actual", f"{_laps_text(no_actual)}: Garmin gave no value of the rep's measure")
    _group_sets(reps, laps, sport)
    return reps, _set_rows(reps, sport)


def _laps_text(numbers: Sequence[int], shown: int = 10) -> str:
    """ "laps 3, 5, 7" (the first `shown`, then "and N more")."""
    text = "lap" + ("s " if len(numbers) > 1 else " ") + ", ".join(str(n) for n in numbers[:shown])
    return text + (f" and {len(numbers) - shown} more" if len(numbers) > shown else "")


def _rep_row(
    lap: Mapping[str, Any], step: Optional[Mapping[str, Any]], target: Optional[Dict[str, Any]], kind: str, sport: str
) -> Dict[str, Any]:
    value = _metric_of(lap, kind)
    if value is not None and not value > 0:
        value = None  # a speed, power or heart rate of 0 is no value (a FIT lap without its sensor)
    row: Dict[str, Any] = {
        "lap": lap["n"],
        "set": None,
        "rep": _rep_label(lap, step, sport),
        "kind": kind,
        "s": _r(lap.get("seconds"), 1),
        "m": _r(lap.get("meters")),
        "_value": value,
        "_target": target,
        "target": None,
        "actual": _show(value, kind, sport),
        "pct": None,
        "band": None,
        "hr": _r(lap.get("hr")),
        "hr_max": _r(lap.get("hr_max")),
    }
    if target is not None:
        low, high = target["low"], target["high"]
        # a pace range: low is the slower pace (Garmin's lower speed)
        row["target"] = {"low": _show(low, kind, sport), "high": _show(high, kind, sport)}
        if value is not None:
            row["pct"] = int(round(value / ((low + high) / 2.0) * 100.0))
            row["band"] = band(value, low, high)
    return row


def _set_rows(reps: Sequence[Dict[str, Any]], sport: str) -> List[Dict[str, Any]]:
    rows = []
    numbers = sorted({r["set"] for r in reps if r["set"] is not None})
    for number in numbers:
        group = [r for r in reps if r["set"] == number]
        kind = group[0]["kind"]
        values = [r["_value"] for r in group if r["_value"] is not None]
        target = group[0]["_target"]
        row: Dict[str, Any] = {
            "set": number,
            "reps": len(group),
            "rep": group[0]["rep"],
            "first_lap": group[0]["lap"],
            "last_lap": group[-1]["lap"],
            "unit": unit_of(kind, sport),
            "target": group[0]["target"],
            "mean": None,
            "pct": None,
            "bands": None,
            "spread": None,
            "fade_pct": None,
            "hr_drift": None,
        }
        if values:
            mean = math.fsum(values) / len(values)
            row["mean"] = _show(mean, kind, sport)
            spread = max(values) - min(values)
            if kind == "speed" and sport != "bike":
                # pace spread in seconds per km (run) or per 100 m (swim)
                per = 100.0 if sport == "swim" else 1000.0
                row["spread"] = _r(per / min(values) - per / max(values))
                row["spread_unit"] = "s"
            else:
                row["spread"] = _r(spread * (3.6 if kind == "speed" else 1.0), 1 if kind == "speed" else 0)
            first, last = group[0]["_value"], group[-1]["_value"]
            if first and last:
                row["fade_pct"] = round((first - last) / first * 100.0, 1)
            if target is not None:
                row["pct"] = int(round(mean / ((target["low"] + target["high"]) / 2.0) * 100.0))
                counts = {"in_range": 0, "near": 0, "off": 0}
                for r in group:
                    if r["band"]:
                        counts[r["band"]] += 1
                row["bands"] = counts
        if group[0]["hr"] is not None and group[-1]["hr"] is not None:
            row["hr_drift"] = group[-1]["hr"] - group[0]["hr"]
        rows.append(row)
    return rows


# --- swims ------------------------------------------------------------------------------------------------------


def _speed(length: Mapping[str, Any]) -> Optional[float]:
    s, m = length.get("seconds"), length.get("meters")
    return m / s if s and m and s > 0 and m > 0 else None


def _pool_m(laps: Sequence[Mapping[str, Any]], given: Optional[float]) -> Optional[float]:
    if given:
        return float(given)
    values = [float(x["meters"]) for lap in laps for x in lap["lengths"] if x.get("active") and x.get("meters")]
    return statistics.median(values) if values else None


def swim_sets(laps: Sequence[Mapping[str, Any]]) -> List[List[int]]:
    """Runs of active laps (lap numbers) of one distance, the rests between them under swim_set_rest_max_s."""
    sets: List[List[int]] = []
    current: List[int] = []
    last_m: Optional[float] = None
    rest = 0.0
    for lap in laps:
        meters = sc.num(lap.get("meters")) or 0.0
        active = meters > 0 and any(x.get("active") for x in lap.get("lengths") or [{"active": True}])
        if not active:
            rest += float(lap.get("seconds") or 0.0)
            continue
        if current and last_m is not None and abs(meters - last_m) < 0.5 and rest <= RULES["swim_set_rest_max_s"]:
            current.append(lap["n"])
        else:
            if len(current) >= 2:
                sets.append(current)
            current = [lap["n"]]
        last_m, rest = meters, 0.0
    if len(current) >= 2:
        sets.append(current)
    return sets


def classify_lengths(laps: Sequence[Dict[str, Any]], missing: Missing) -> List[Dict[str, Any]]:
    """Every length with its lap, class and markers (the rules in the module docstring), in order."""
    rows: List[Dict[str, Any]] = []
    for lap in laps:
        for length in lap.get("lengths") or []:
            row = dict(length, lap=lap["n"], cls="rest", kick=False, error=False)
            if length.get("active"):
                row["cls"] = "drill" if length.get("stroke") == "drill" else "normal"
            rows.append(row)
    kick_max = RULES["kick_strokes_max"]
    ref: Dict[str, Tuple[float, float]] = {}
    for stroke in sorted({r["stroke"] for r in rows if r["cls"] == "normal" and r["stroke"]}):
        pool = [
            r
            for r in rows
            if r["cls"] == "normal" and r["stroke"] == stroke and (r.get("strokes") or 0) > kick_max and _speed(r)
        ]
        if len(pool) < RULES["median_min_lengths"]:
            _miss(
                missing,
                f"swim.fins_check.{stroke}",
                f"fewer than {RULES['median_min_lengths']} {stroke} lengths with strokes for a median",
            )
            continue
        ref[stroke] = (
            statistics.median([float(_speed(r) or 0.0) for r in pool]),
            statistics.median([float(r["strokes"]) for r in pool]),
        )
    if any(r["cls"] == "normal" and not r.get("stroke") for r in rows):
        _miss(missing, "swim.fins_check.unknown_stroke", "Garmin gave no stroke type for some lengths")
    loose: List[Dict[str, Any]] = []
    for r in rows:
        if r["cls"] != "normal":
            continue
        strokes = r.get("strokes")
        if strokes is not None and strokes <= kick_max:
            r["kick"] = True
            continue
        if r.get("stroke") not in ref or strokes is None or _speed(r) is None:
            continue
        med_speed, med_strokes = ref[r["stroke"]]
        speed = float(_speed(r) or 0.0)
        if speed >= RULES["length_error_fast_ratio"] * med_speed or (
            speed <= RULES["length_error_slow_ratio"] * med_speed
            and strokes >= RULES["length_error_strokes_ratio"] * med_strokes
        ):
            r["error"] = True
            continue
        if speed >= RULES["fins_speed_ratio"] * med_speed:
            if strokes <= RULES["fins_strokes_ratio"] * med_strokes:
                r["cls"] = "fins_suspected"
            elif strokes <= RULES["fins_set_strokes_ratio"] * med_strokes:
                loose.append(r)
    lap_set = {n: i for i, group in enumerate(swim_sets(laps)) for n in group}
    for r in loose:
        group = lap_set.get(r["lap"])
        strict = sum(1 for x in rows if x["cls"] == "fins_suspected" and lap_set.get(x["lap"]) == group)
        if group is not None and strict >= RULES["fins_set_min_strict"]:
            r["cls"] = "fins_suspected"
            r["by_set"] = True
    return rows


def _per25(value: float, meters: float) -> float:
    return value * 25.0 / meters


def best_normal_s(rows: Sequence[Mapping[str, Any]], pool_m: float, target: float) -> Optional[float]:
    """The fastest time (s) for `target` m over consecutive normal lengths of one lap (no fins, drill, kick, rest or
    length-error length), scaled to `target` when the pool does not divide it; None when no run of lengths covers
    it, or when the pool is more than 10% off a whole number of lengths. get_metric_trend's swim best efforts use
    it too, so the trend and this answer give the same number."""
    k = max(1, int(round(target / pool_m)))
    if abs(k * pool_m - target) > 0.1 * target:
        return None
    best: Optional[float] = None
    by_lap: Dict[int, List[Mapping[str, Any]]] = {}
    for r in rows:
        by_lap.setdefault(r["lap"], []).append(r)
    for items in by_lap.values():
        for i in range(len(items) - k + 1):
            window = items[i : i + k]
            if all(w["cls"] == "normal" and not w["kick"] and not w["error"] and w.get("seconds") for w in window):
                total = math.fsum(float(w["seconds"]) for w in window) * target / (k * pool_m)
                best = total if best is None or total < best else best
    return best


def _best(rows: Sequence[Mapping[str, Any]], pool_m: float) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for target in BEST_DISTANCES_M:
        k = max(1, int(round(target / pool_m)))
        if abs(k * pool_m - target) > 0.1 * target:
            continue
        out[str(target)] = _r(best_normal_s(rows, pool_m, target), 1)
    return out


# A declared class (activity_feedback.LENGTH_CLASSES) -> the length's class here.
_DECLARED = {"normal": "normal", "fins": "fins", "drill": "drill", "rest": "rest", "kick": "kick"}


def apply_feedback(rows: List[Dict[str, Any]], feedback: Mapping[str, Any], missing: Missing) -> Dict[str, Any]:
    """The athlete's classes over the rules' (module docstring), in place; the swim block's "feedback" part.
    feedback: {"equipment": [...] or None, "over": {length number: declared class}}. Equipment None: none was
    declared (the suspicion stays); []: the athlete declared no equipment (the suspicion clears)."""
    given = feedback.get("equipment")
    equipment: Optional[List[str]] = None if given is None else list(given)
    over: Mapping[Any, str] = feedback.get("over") or {}
    numbers = {r.get("n") for r in rows}
    applied = cleared = 0
    ignored = [n for n in over if n not in numbers]
    for r in rows:
        declared = over.get(r.get("n"))
        if declared in _DECLARED:
            if not r.get("active") and declared != "rest":
                ignored.append(r["n"])
                continue
            r.update(cls=_DECLARED[declared], kick=False, error=False, src="declared")
            r.pop("by_set", None)
            applied += 1
        elif r["cls"] == "fins_suspected" and equipment is not None and "fins" in equipment:
            r.update(cls="fins", src="declared")
        elif r["cls"] == "fins_suspected" and equipment is not None:
            r.update(cls="normal", src="declared")
            cleared += 1
    if ignored:
        _miss(
            missing,
            "swim.feedback.lengths_override",
            f"{len(ignored)} declared length(s) left out: no such length, or a length with no distance (only rest)",
        )
    part: Dict[str, Any] = {
        "lengths_declared": applied,
        "fins": "declared"
        if any(r["cls"] == "fins" for r in rows)
        else "suspected"
        if any(r["cls"] == "fins_suspected" for r in rows)
        else None,
    }
    if cleared:
        part["fins_suspected_cleared"] = cleared
        why = "Declared: no equipment" if not equipment else "Equipment logged without fins"
        part["note"] = f"{why}: {cleared} length(s) that looked like fins count as normal."
    return part


def normal_stats(
    rows: Sequence[Mapping[str, Any]], pool: float, stroke: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """The statistics of the normal lengths (of one stroke, or all): count, median time, strokes and SWOLF per
    25 m; None without a normal length. The swim block and get_metric_trend both read them from here."""
    clean = [
        r
        for r in rows
        if r["cls"] == "normal"
        and not r["kick"]
        and not r["error"]
        and r.get("seconds")
        and (stroke is None or r.get("stroke") == stroke)
    ]
    if not clean:
        return None
    times = [_per25(float(r["seconds"]), pool) for r in clean]
    with_strokes = [r for r in clean if r.get("strokes") is not None]
    out: Dict[str, Any] = {
        "lengths": len(clean),
        "median_s_per_25m": round(statistics.median(times), 1),
        "median_strokes_per_25m": None,
        "median_swolf_25m": None,
    }
    if with_strokes:
        out["median_strokes_per_25m"] = round(
            statistics.median([_per25(float(r["strokes"]), pool) for r in with_strokes]), 1
        )
        out["median_swolf_25m"] = round(
            statistics.median([_per25(float(r["seconds"]) + float(r["strokes"]), pool) for r in with_strokes]), 1
        )
    return out


def swim_block(
    laps: Sequence[Dict[str, Any]],
    pool_given: Optional[float],
    missing: Missing,
    feedback: Optional[Mapping[str, Any]] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """(the swim block, every length's row) of a pool swim; `feedback` (apply_feedback) only with a record."""
    rows = classify_lengths(laps, missing)
    declared = apply_feedback(rows, feedback, missing) if feedback is not None else None
    pool = _pool_m(laps, pool_given)
    classes = ("normal", "fins_suspected", "drill", "rest") + (("fins", "kick") if declared is not None else ())
    counts = {c: sum(1 for r in rows if r["cls"] == c) for c in classes}
    block: Dict[str, Any] = {
        "pool_m": _r(pool, 2),
        "lengths": counts,
        "kick_suspected": sum(1 for r in rows if r["kick"]),
        "length_error_suspected": sum(1 for r in rows if r["error"]),
        "normal": None,
        "fins_suspected": [
            {"n": r.get("n"), "lap": r["lap"], "s": _r(r.get("seconds"), 1), "strokes": _r(r.get("strokes"))}
            for r in rows
            if r["cls"] == "fins_suspected"
        ][:FINS_LISTED],
    }
    if declared is not None:
        block["feedback"] = declared
    if not rows:
        _miss(missing, "swim.lengths", "Garmin gave no pool lengths for this swim")
        return block, rows
    if pool is None:
        _miss(missing, "swim.pool_m", "Garmin gave no pool length")
        return block, rows
    normal = normal_stats(rows, pool)
    if normal is None:
        _miss(missing, "swim.normal", "no normal length to measure")
        return block, rows
    normal["best_s"] = _best(rows, pool)
    if normal["median_strokes_per_25m"] is None:
        _miss(missing, "swim.normal.median_strokes_per_25m", "Garmin gave no stroke counts")
    block["normal"] = normal
    return block, rows


# The yard pools (20, 25, 33 1/3 and 50 yd) in metres: a set's rep in such a pool is named in yards.
YARD_POOLS_M = (18.288, 22.86, 30.48, 45.72)
YARD_M = 0.9144


def pool_unit(pool_m: Optional[float]) -> str:
    """ "yd" for a yard pool (YARD_POOLS_M, within 2 cm), else "m"."""
    if pool_m and any(abs(float(pool_m) - y) <= 0.02 for y in YARD_POOLS_M):
        return "yd"
    return "m"


def _rep_distance(meters: float, unit: str) -> str:
    """ "100 m", or "100 yd" for 91.44 m in a yard pool."""
    return f"{int(round(meters / YARD_M))} yd" if unit == "yd" else f"{int(round(meters))} m"


def swim_set_rows(
    laps: Sequence[Dict[str, Any]], rows: Sequence[Mapping[str, Any]], pool_m: Optional[float] = None
) -> List[Dict[str, Any]]:
    """One row per swim set: reps, rep distance (in yards in a yard pool), its first and last lap, mean time and
    pace, spread and fade (s), HR drift, and how many of its lengths are fins_suspected."""
    unit = pool_unit(pool_m)
    by_n = {lap["n"]: lap for lap in laps}
    out = []
    for i, group in enumerate(swim_sets(laps), 1):
        items = [by_n[n] for n in group]
        secs = [float(x["seconds"]) for x in items if x.get("seconds")]
        meters = float(items[0].get("meters") or 0.0)
        row: Dict[str, Any] = {
            "set": i,
            "reps": len(items),
            "rep": _rep_distance(meters, unit),
            "first_lap": group[0],
            "last_lap": group[-1],
            "mean_s": _r(math.fsum(secs) / len(secs), 1) if secs else None,
            "pace_100m": _pace(meters * len(secs) / math.fsum(secs), 100.0) if secs and meters else None,
            "spread_s": _r(max(secs) - min(secs), 1) if secs else None,
            "fade_s": _r(float(items[-1]["seconds"]) - float(items[0]["seconds"]), 1)
            if items[0].get("seconds") and items[-1].get("seconds")
            else None,
            "hr_drift": _r(items[-1]["hr"] - items[0]["hr"]) if items[0].get("hr") and items[-1].get("hr") else None,
            "fins_suspected": sum(1 for r in rows if r["lap"] in group and r["cls"] == "fins_suspected"),
        }
        out.append(row)
    return out


# --- thresholds and context -------------------------------------------------------------------------------------


def thresholds_block(sport: str, raw: Mapping[str, Any], missing: Missing) -> Dict[str, Any]:
    """The sport's threshold(s), each {value, date, source}; null and listed when Garmin gave none."""
    out: Dict[str, Any] = {}
    if sport == "bike":
        ftp_raw = raw.get("ftp")
        records = ftp_raw if isinstance(ftp_raw, list) else [ftp_raw]
        rec = next((r for r in records if isinstance(r, dict) and _pos(r.get("functionalThresholdPower"))), None)
        if rec is None:
            out["ftp_w"] = None
            _miss(missing, "thresholds.ftp_w", raw.get("ftp_why") or "Garmin gave no cycling FTP")
        else:
            out["ftp_w"] = {
                "value": _r(_pos(rec.get("functionalThresholdPower"))),
                "date": _date10(rec.get("calendarDate")),
                "source": "garmin_cycling_ftp",
            }
    elif sport == "run":
        shr = sc.dig(raw.get("lactate"), "speed_and_heart_rate")
        shr = shr if isinstance(shr, dict) else {}
        speed = ds.lt_speed_mps(shr.get("speed"))
        hr = _pos(shr.get("heartRate"))
        date = _date10(shr.get("calendarDate"))
        why = raw.get("lactate_why") or "Garmin gave no lactate threshold"
        out["lt_pace"] = (
            {"value": ds.pace_min_km(speed), "unit": "min/km", "date": date, "source": "garmin_lactate_threshold"}
            if speed
            else None
        )
        out["lt_hr"] = {"value": _r(hr), "date": date, "source": "garmin_lactate_threshold"} if hr else None
        if not speed:
            _miss(missing, "thresholds.lt_pace", why)
        if not hr:
            _miss(missing, "thresholds.lt_hr", why)
    elif sport == "swim" and raw.get("swim_estimate") is not None:
        pace_s, used = raw["swim_estimate"]
        if pace_s is None:
            out["swim_threshold_pace"] = None
            _miss(missing, "thresholds.swim_threshold_pace", f"too few pool swims of 800 m or more in 8 weeks ({used})")
        else:
            out["swim_threshold_pace"] = {
                "value": f"{int(pace_s) // 60}:{int(pace_s) % 60:02d}",
                "unit": "min/100m",
                "date": raw.get("swim_date"),
                "source": "estimate_from_pool_swims_8_weeks",
                "swims_used": used,
                "includes_fins_lengths": True,
            }
    elif sport == "swim":
        out["swim_threshold_pace"] = None
        _miss(missing, "thresholds.swim_threshold_pace", raw.get("swim_why") or "the swim list could not be read")
    return out


def swim_estimate(activities: Any, day: dt.date) -> Tuple[Optional[float], int]:
    """plan_swim.estimate_threshold over the pool swims of the weeks to `day` (plan_tools.swim_activities)."""
    import plan_swim
    import plan_tools

    return plan_swim.estimate_threshold(plan_tools.swim_activities(activities, day), day)


def context_block(day: str, raw: Mapping[str, Any], missing: Missing, key_mode: bool) -> Dict[str, Any]:
    out: Dict[str, Any] = {"sleep": None, "readiness": None, "previous_day": None}
    dto = ds.night(raw.get("sleep"), day)
    if dto is None:
        _miss(missing, "context.sleep", raw.get("sleep_why") or "Garmin has no synced sleep for that night")
    else:
        secs = sc.num(dto.get("sleepTimeSeconds"))
        out["sleep"] = {
            "date": day,
            "hours": round(float(secs) / 3600.0, 1) if secs else None,
            "score": _r(_pos(sc.dig(dto, "sleepScores", "overall", "value"))),
        }
    if key_mode:
        _miss(missing, "context.readiness", sc.NOT_WITH_KEY)
    else:
        snap = ds.morning_snapshot(ds.readiness_snapshots(raw.get("readiness"), day))
        if snap is None:
            _miss(missing, "context.readiness", raw.get("readiness_why") or "Garmin has no readiness for that morning")
        else:
            level = str(snap.get("level") or "").upper()
            out["readiness"] = {
                "score": _r(_pos(snap.get("score"))),
                "level": level if re.fullmatch(r"[A-Z_]{1,20}", level) else None,
            }
    prev = raw.get("previous")
    if not isinstance(prev, list):
        _miss(
            missing, "context.previous_day", raw.get("previous_why") or "the day before's activities could not be read"
        )
    else:
        loads = [_load(a.get("activityTrainingLoad")) for a in prev if isinstance(a, dict)]
        known = [x for x in loads if x is not None]
        out["previous_day"] = {
            "date": (dt.date.fromisoformat(day) - dt.timedelta(days=1)).isoformat(),
            "activities": len(loads),
            "load": (_r(math.fsum(known), 1) if len(known) == len(loads) else None) if loads else 0,
        }
        if len(known) < len(loads):
            _miss(missing, "context.previous_day.load", "Garmin gave no load for some of that day's activities")
    return out


# --- the answer -------------------------------------------------------------------------------------------------


def _clean_rep(rep: Mapping[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in rep.items() if not k.startswith("_") and k != "kind"}


def _swim_part(
    out: Dict[str, Any],
    laps: List[Dict[str, Any]],
    inputs: Mapping[str, Any],
    missing: Missing,
    flags: List[str],
    sink: Optional[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """The swim block, its sets and flags into `out`; the detailed rows."""
    block, rows = swim_block(laps, inputs.get("pool_m"), missing, inputs.get("swim_feedback"))
    if sink is not None:
        sink.update(rows=rows, pool=_pool_m(laps, inputs.get("pool_m")))
    out["sets"] = swim_set_rows(laps, rows, _pool_m(laps, inputs.get("pool_m")))
    out["swim"] = block
    if block["fins_suspected"]:
        flags.append("fins_suspected")
    if block["length_error_suspected"]:
        flags.append("length_errors_suspected")
    if block["kick_suspected"]:
        flags.append("kick_lengths_suspected")
    has_hr = any(lap.get("hr") for lap in laps)
    if has_hr and inputs.get("hr_strap") is not True:
        flags.append("wrist_hr_in_water_low_confidence")
        out["activity"]["hr_source"] = "wrist" if inputs.get("hr_strap") is False else "wrist_assumed"
    return [
        {
            "n": r.get("n"),
            "lap": r["lap"],
            "cls": r["cls"],
            "s": _r(r.get("seconds"), 1),
            "strokes": _r(r.get("strokes")),
            "stroke": r.get("stroke"),
            **({"note": "length_error_suspected"} if r["error"] else {}),
            **({"note": "kick_suspected"} if r["kick"] else {}),
            **({"src": "declared"} if r.get("src") else {}),
        }
        for r in rows
    ]


def _interval_part(
    out: Dict[str, Any],
    laps: List[Dict[str, Any]],
    inputs: Mapping[str, Any],
    sport: str,
    ftp: Optional[float],
    missing: Missing,
    used: Dict[str, Any],
    sink: Optional[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """The reps and sets of a run, ride or other activity into `out`; (the detailed rows, the workout block)."""
    workout: Dict[str, Any] = {"linked": False, "match": None}
    if sport == "swim":
        _miss(missing, "swim.lengths", "an open-water swim has no pool lengths")
    if inputs.get("matched") is not None:  # derive(): the steps as the extract stored them
        steps, how = inputs["matched"]
    else:
        steps, how = match_steps(laps, inputs.get("workout"), inputs.get("fit_steps"))
    linked = how is not None
    if inputs.get("workout") is not None or inputs.get("fit_steps"):
        workout = {"linked": linked, "match": how}
        if not linked:
            _miss(missing, "workout.match", "the laps do not meet the planned workout's steps")
    elif inputs.get("workout_why"):
        _miss(missing, "workout", str(inputs["workout_why"]))
    reps, sets = intervals(laps, steps, sport, ftp, linked, missing)
    if sink is not None:
        sink.update(steps=steps if linked else [None] * len(laps), ftp=ftp, sets=sets)
    used.update({k: RULES[k] for k in _RULES_INTERVALS})
    if how == "lap_order":
        used.update({k: RULES[k] for k in _RULES_STEP_ORDER})
    out["sets"] = sets
    out["reps"] = {
        "count": len(reps),
        "in_sets": sum(1 for r in reps if r["set"] is not None),
        "bands": {b: sum(1 for r in reps if r["band"] == b) for b in ("in_range", "near", "off")} if linked else None,
    }
    return [_clean_rep(r) for r in reps], workout


def feel_block(
    record: Mapping[str, Any], history: Optional[Sequence[Mapping[str, Any]]], missing: Missing
) -> Dict[str, Any]:
    """The answer's "feedback" block from the athlete's record and their earlier records (module docstring)."""
    rpe = record.get("rpe")
    out: Dict[str, Any] = {
        "rpe": rpe,
        "srpe": record.get("srpe"),
        "equipment": None if record.get("equipment") is None else list(record["equipment"]),
        "usual_rpe": None,
        "felt_harder_than_usual": None,
    }
    if record.get("srpe") is None:
        _miss(missing, "feedback.srpe", "Garmin gave no moving time for this activity")
    days, least = int(RULES["felt_harder_days"]), int(RULES["felt_harder_min_records"])
    values = [h["rpe"] for h in history or [] if isinstance(h.get("rpe"), int) and not isinstance(h["rpe"], bool)]
    if record.get("intensity_band") is None:
        _miss(missing, "feedback.usual_rpe", "Garmin gave no training-effect label, so there is no usual effort")
    elif history is None:
        _miss(missing, "feedback.usual_rpe", "the earlier records could not be read")
    elif len(values) < least:
        _miss(
            missing,
            "feedback.usual_rpe",
            f"{len(values)} earlier record(s) of this sport and intensity in {days} days; {least} are needed",
        )
    else:
        median = statistics.median(values)
        out["usual_rpe"] = {"median": _r(median, 1), "n": len(values), "days": days}
        if isinstance(rpe, int):
            out["felt_harder_than_usual"] = bool(rpe >= median + RULES["felt_harder_rpe_over_median"])
    return out


def analysis_from(
    inputs: Mapping[str, Any], response_format: str = "concise", sink: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """The answer from what the Garmin calls gave (pure; the tests call it). inputs: activity (get_activity's
    answer), activity_id (the shown id), laps (normalised, or None), source ("splits" or "fit"), workout (curated
    or None), workout_why, fit_steps, pool_m, hr_strap (True, False or None: not known), key_mode, thresholds
    (raw), context (raw), missing (from the calls); with ACTIVITY_FEEDBACK=on and a record: feedback (its
    activity_feedback.record()), rpe_history (its earlier records, or None) and swim_feedback (apply_feedback's).
    derive() gives matched (steps, how) instead of a workout. `sink` receives what extract_from() and
    trend_numbers() need."""
    missing: Missing = [dict(m) for m in inputs.get("missing") or []]
    facts = activity_facts(inputs.get("activity"))
    sport, laps = facts["sport"], inputs.get("laps")
    flags: List[str] = []
    out: Dict[str, Any] = {
        "kind": "activity_analysis",
        "rules_version": ANALYSIS_RULES_VERSION,
        "format": response_format,
        "activity": {
            "id": inputs.get("activity_id"),
            "type": facts["type"],
            "sport": sport,
            "date": facts["date"],
            "start_local": facts["start_local"],
            "laps": len(laps) if isinstance(laps, list) else None,
            "source": inputs.get("source"),
        },
        "totals": facts["totals"],
    }
    for key, value in facts["totals"].items():
        if value is None:
            _miss(missing, f"totals.{key}", "Garmin gave no value")
    used: Dict[str, Any] = {}
    thresholds = thresholds_block(sport, inputs.get("thresholds") or {}, missing)
    ftp = sc.num(sc.dig(thresholds, "ftp_w", "value"))
    detail: List[Dict[str, Any]] = []
    workout: Dict[str, Any] = {"linked": False, "match": None}
    if not isinstance(laps, list):
        _miss(missing, "laps", inputs.get("laps_why") or "Garmin gave no laps for this activity")
        out["sets"] = []
    elif sport == "swim" and facts["pool"]:
        detail = _swim_part(out, laps, inputs, missing, flags, sink)
        used.update({k: RULES[k] for k in _RULES_SWIM})
        if inputs.get("workout") is not None:
            workout = {"linked": True, "match": None}
            _miss(missing, "workout.steps", "a swim's sets are read from its laps and lengths, not matched to steps")
    else:
        detail, workout = _interval_part(out, laps, inputs, sport, ftp, missing, used, sink)
    out["workout"] = workout
    shown = int(RULES["concise_sets_max"])
    if len(out["sets"]) > shown and response_format == "concise":
        out["sets_not_shown"] = len(out["sets"]) - shown
        out["sets"] = out["sets"][:shown]
    if response_format == "detailed":
        cap = int(RULES["detailed_rows_max"])
        shown_rows = detail[:cap]
        if sport == "swim" and facts["pool"]:
            # past the cap, the fins_suspected lengths still come, each with its n (log_feedback's length)
            shown_rows += [r for r in detail[cap:] if r.get("cls") == "fins_suspected"][:cap]
        out["lengths" if sport == "swim" and facts["pool"] else "rep_list"] = shown_rows
        if len(detail) > len(shown_rows):
            out["rows_not_shown"] = len(detail) - len(shown_rows)
    out["thresholds"] = thresholds
    if facts["date"]:
        out["context"] = context_block(
            facts["date"], inputs.get("context") or {}, missing, bool(inputs.get("key_mode"))
        )
    else:
        _miss(missing, "context", "Garmin gave no start date for the activity")
    record = inputs.get("feedback")
    if isinstance(record, Mapping):
        out["feedback"] = feel_block(record, inputs.get("rpe_history"), missing)
        used.update({k: RULES[k] for k in _RULES_FEEL})
        if out["feedback"]["felt_harder_than_usual"]:
            flags.append("felt_harder_than_usual")
    elif inputs.get("feedback_why"):
        _miss(missing, "feedback", str(inputs["feedback_why"]))
    out["flags"] = flags
    out["thresholds_used"] = used
    out["missing"] = missing
    return out


# --- stored analyses (ANALYSIS_STORE=on) ----------------------------------------------------------------------

# A lap's step type -> the extract's kind (any other type is work: "interval").
_EASY_KIND = {"warmup": "warmup", "cooldown": "cooldown", "recovery": "recovery", "recover": "recovery", "rest": "rest"}
# Garmin's (or the FIT file's) lap intensity -> the extract's kind; any other value is "other" (work).
_INTENSITY_KINDS = frozenset(analysis_store.LAP_KINDS)
# The totals and flags an extract holds; stored_view() keeps only these.
STORED_TOTALS = ("duration_min", "distance_km", "distance_m", "avg_hr", "avg_power", "np")
# An extract without its sport's type key: a type key of that sport.
_SPORT_TYPE = {"run": "running", "bike": "cycling", "swim": "lap_swimming", "other": "other"}
STORED_FLAGS = ("fins_suspected", "length_errors_suspected", "kick_lengths_suspected")


def _intensity_kind(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).lower()
    return text if text in _INTENSITY_KINDS else "other"


def _length_input_cls(length: Mapping[str, Any]) -> str:
    """The class a length starts from before the rules: rest (no distance), drill (Garmin's stroke) or normal."""
    if not length.get("active"):
        return "rest"
    return "drill" if length.get("stroke") == "drill" else "normal"


def _swim_feedback(record: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """apply_feedback's input from an activity_feedback record; None without one, or when it declares nothing
    about the swim (no equipment given, no lengths). The record's equipment is None when it was never given and
    [] when the athlete gave an empty list (no equipment)."""
    if not isinstance(record, Mapping):
        return None
    over = {int(o["length"]): str(o["class"]) for o in record.get("lengths_override") or [] if isinstance(o, Mapping)}
    given = record.get("equipment")
    if given is None and not over:
        return None
    return {"equipment": None if given is None else list(given), "over": over}


def _one_work_step(steps: Sequence[Optional[Mapping[str, Any]]]) -> bool:
    """True when the laps met one work step only and its laps run together (no easy lap between them): a steady
    workout (warm-up, one work step, cool-down; auto-laps may cut the work step into several laps). Its laps are
    "active" in the extract, not "interval", so get_metric_trend counts the session as steady (review C5); a
    repeat of work and rest steps stays "interval"."""
    work = [
        i for i, step in enumerate(steps) if step is not None and str(step.get("type") or "").lower() not in _EASY_KIND
    ]
    if not work or len({id(steps[i]) for i in work}) != 1:
        return False
    return work == list(range(work[0], work[-1] + 1))


def extract_from(inputs: Mapping[str, Any], sink: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """The compact numeric extract (analysis_store.check_extract's schema) of one analysis: what derive() needs to
    give the stored parts of the answer again. None without a date or laps (nothing to store)."""
    raw = inputs.get("activity")
    a: Dict[str, Any] = raw if isinstance(raw, dict) else {}
    summary = a.get("summaryDTO")
    s: Mapping[str, Any] = summary if isinstance(summary, dict) else a
    facts = activity_facts(a)
    laps = inputs.get("laps")
    if not facts["date"] or not isinstance(laps, list):
        return None
    steps: Sequence[Optional[Mapping[str, Any]]] = sink.get("steps") or [None] * len(laps)
    steady = _one_work_step(steps)
    rows: List[Dict[str, Any]] = []
    for i, (lap, step) in enumerate(zip(laps, steps)):
        row: Dict[str, Any] = {
            "s": lap.get("seconds"),
            "m": lap.get("meters"),
            "v": lap.get("speed"),
            "p": lap.get("power"),
            "hr": lap.get("hr"),
            "step": None,
            "kind": _intensity_kind(lap.get("intensity")),
            "lo": None,
            "hi": None,
            "tt": None,
        }
        if step is not None:
            index = lap.get("step_index")
            row["step"] = index if isinstance(index, int) else i
            row["kind"] = _EASY_KIND.get(str(step.get("type") or "").lower(), "active" if steady else "interval")
            target, _why = rep_target(step, facts["sport"], sink.get("ftp"))
            if target is not None:
                row.update(lo=target["low"], hi=target["high"], tt=target["kind"])
        rows.append(row)
    feedback = inputs.get("swim_feedback")
    over: Mapping[int, str] = feedback.get("over") or {} if isinstance(feedback, Mapping) else {}
    lengths = [
        {
            "lap": lap["n"],
            "s": length.get("seconds"),
            "m": length.get("meters"),
            "n": length.get("strokes"),
            "stroke": length.get("stroke"),
            "cls": _length_input_cls(length),
            "ov": over.get(length.get("n")),
        }
        for lap in laps
        for length in lap.get("lengths") or []
    ]
    return analysis_store.check_extract(
        {
            "sport": facts["sport"],
            "date": facts["date"],
            "type": facts["type"],
            "seconds": _pos(s.get("duration")),
            "meters": _pos(s.get("distance")),
            "avg_hr": _pos(s.get("averageHR")),
            "avg_power": _pos(s.get("averagePower")),
            "np": _pos(s.get("normalizedPower")),
            "ascent_m": _nonneg(s.get("elevationGain")),
            "pool_m": sink.get("pool"),
            "laps": rows,
            "lengths": lengths,
            "equipment": feedback.get("equipment") if isinstance(feedback, Mapping) else None,
        }
    )


def inputs_from_extract(extract: Mapping[str, Any]) -> Dict[str, Any]:
    """analysis_from's inputs rebuilt from an extract (checked again): no Garmin call, no thresholds or context."""
    x = analysis_store.check_extract(extract)
    key = x["type"] if x["type"] and sc.sport_group(x["type"]) == x["sport"] else _SPORT_TYPE[x["sport"]]
    activity = {
        "activityTypeDTO": {"typeKey": key},
        "summaryDTO": {
            "startTimeLocal": x["date"] + "T00:00:00",
            "duration": x["seconds"],
            "distance": x["meters"],
            "averageHR": x["avg_hr"],
            "averagePower": x["avg_power"],
            "normalizedPower": x["np"],
        },
    }
    laps: List[Dict[str, Any]] = []
    for i, lap in enumerate(x["laps"]):
        laps.append(
            {
                "n": i + 1,
                "seconds": lap["s"],
                "meters": lap["m"],
                "speed": lap["v"],
                "power": lap["p"],
                "hr": lap["hr"],
                "hr_max": None,
                "step_index": None,
                "intensity": lap["kind"],
                "lengths": [],
            }
        )
    over: Dict[int, str] = {}
    for j, length in enumerate(x["lengths"], 1):
        active = length["cls"] != "rest"
        if length["ov"] is not None:
            over[j] = length["ov"]
        lap_n = length["lap"]
        if isinstance(lap_n, int) and 1 <= lap_n <= len(laps):
            laps[lap_n - 1]["lengths"].append(
                {
                    "n": j,
                    "seconds": length["s"],
                    "meters": length["m"] if active else 0.0,
                    "strokes": length["n"] if active else None,
                    "stroke": length["stroke"] if active else None,
                    "active": active,
                    "hr": None,
                }
            )
    steps: List[Optional[Dict[str, Any]]] = []
    for lap in x["laps"]:
        if lap["step"] is None:
            steps.append(None)
            continue
        target = None
        if lap["tt"] is not None and lap["lo"] is not None and lap["hi"] is not None:
            target = {"kind": lap["tt"], "low": lap["lo"], "high": lap["hi"]}
        steps.append({"type": lap["kind"] if lap["kind"] in _EASY_KIND else "interval", "_resolved": target})
    linked = any(step is not None for step in steps)
    inputs: Dict[str, Any] = {
        "activity": activity,
        "activity_id": None,
        "laps": laps,
        "pool_m": x["pool_m"],
        "matched": (steps, "extract") if linked else ([None] * len(laps), None),
        "missing": [],
    }
    if x["equipment"] is not None or over:
        inputs["swim_feedback"] = {"equipment": None if x["equipment"] is None else list(x["equipment"]), "over": over}
    return inputs


def stored_view(answer: Mapping[str, Any]) -> Dict[str, Any]:
    """The parts of an answer an extract holds (no thresholds, context, workout link, feedback, missing or rows),
    cleaned to numbers and code words (analysis_store.clean_result), rules_version as text: what is stored."""
    activity = answer.get("activity") or {}
    view: Dict[str, Any] = {
        "kind": answer.get("kind"),
        "rules_version": str(answer.get("rules_version")),
        "activity": {k: activity.get(k) for k in ("type", "sport", "date")},
        "totals": {k: v for k, v in (answer.get("totals") or {}).items() if k in STORED_TOTALS},
        "sets": answer.get("sets"),
    }
    for key in ("sets_not_shown", "reps", "swim"):
        if key in answer:
            view[key] = answer[key]
    view["flags"] = [f for f in answer.get("flags") or [] if f in STORED_FLAGS]
    return analysis_store.clean_result(view)


def derive(extract: Mapping[str, Any]) -> Dict[str, Any]:
    """The stored answer from an extract alone, by these rules: no Garmin call (analysis_store's Analyzer.derive)."""
    return stored_view(analysis_from(inputs_from_extract(extract), "concise"))


def trend_numbers(extract: Mapping[str, Any]) -> Dict[str, Any]:
    """The numbers get_metric_trend keeps for one session, by these same rules (analysis_trend.session_metrics):
    {"swim": {"" or a stroke: normal_stats()}, "swim_best": {"100" / "400": best_normal_s() or None},
    "sets": [(reps, % of target)] of the sets that have one, "interval_sets": a set's reps have other laps between
    them}."""
    sink: Dict[str, Any] = {}
    analysis_from(inputs_from_extract(extract), "detailed", sink)
    swim: Dict[str, Any] = {}
    rows, pool = sink.get("rows"), sink.get("pool")
    if rows is not None and pool:
        for stroke in ("",) + tuple(sorted(_STROKES - {"drill", "mixed", "im"})):
            swim[stroke] = normal_stats(rows, float(pool), stroke or None)
    swim_best: Dict[str, Optional[float]] = {}
    if rows is not None and pool:
        for target in TREND_SWIM_EFFORTS_M:
            swim_best[str(target)] = best_normal_s(rows, float(pool), target)
    all_sets = sink.get("sets") or []
    sets = [(int(r["reps"]), float(r["pct"])) for r in all_sets if r.get("pct") is not None]
    # A set whose reps have other laps between them (recoveries) is an interval session, linked or not.
    gaps = any(int(r["last_lap"]) - int(r["first_lap"]) + 1 > int(r["reps"]) for r in all_sets)
    return {"swim": swim, "swim_best": swim_best, "sets": sets, "interval_sets": gaps}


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


def _link_entry(
    entries: Sequence[Mapping[str, Any]], activity_id: int, sport: str
) -> Tuple[Optional[Mapping[str, Any]], Optional[str]]:
    for e in entries:
        if sc.path_int_id(e.get("associatedActivityId")) == activity_id:
            return e, None
    same = [e for e in entries if sc.sport_group(e.get("workoutType")) == sport and not e.get("associatedActivityId")]
    if len(same) == 1:
        return same[0], None
    if len(same) > 1:
        return None, "several planned workouts of this sport that day; none is linked to the activity"
    return None, "no planned workout of this sport on the Garmin calendar that day"


def _curate(raw: Any) -> Optional[Dict[str, Any]]:
    curate = ds._upstream("workouts", "_curate_workout_details")
    if curate is None or not isinstance(raw, dict) or not raw:
        return None
    try:
        out = curate(raw)
    except Exception:  # noqa: BLE001 - an unreadable workout is no workout
        return None
    return out if isinstance(out, dict) else None


def _calls(
    client: Any, number: int, facts: Mapping[str, Any], key_mode: bool, store_only: bool = False
) -> Dict[str, sc.Call]:
    """The second round: the laps, the calendar of the day, the sport's threshold and the context. store_only
    (analyze_for_store, the history worker): only the laps and a ride's FTP; never the calendar, which the
    worker's guarded client does not read (a GraphQL POST)."""
    day, sport = facts["date"], facts["sport"]
    calls: Dict[str, sc.Call] = {
        "laps": sc.call(sc.client_method(client, "download_activity" if key_mode else "get_activity_splits"), number)
    }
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
            calls["schedule"] = sc.call(sc.client_method(client, "query_garmin_graphql"), ds.schedule_query(day, day))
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
    sport: str,
    remaining: float,
) -> None:
    """The linked planned workout (curated), or workout_why."""
    entries = ds.schedule_entries(sc.data_of(results.get("schedule")))
    if entries is None:
        inputs["workout_why"] = _why(results.get("schedule"), "the Garmin calendar could not be read")
        _source_failed(inputs, "schedule")
        return
    entry, why = _link_entry(entries, number, sport)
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
    inputs["workout"] = curated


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
        _calls(client, number, facts, key_mode, store_only), timeout_s=CALL_TIMEOUT_S, deadline_s=remaining
    )
    inputs: Dict[str, Any] = {
        "activity": activity,
        "activity_id": number,
        "key_mode": key_mode,
        "source": "fit" if key_mode else "splits",
        "missing": [],
    }
    await _lap_inputs(inputs, results, key_mode, store_only)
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
    if day and isinstance(swims, list):
        inputs["thresholds"]["swim_estimate"] = swim_estimate(swims, dt.date.fromisoformat(day))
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
    elif not key_mode and day:
        remaining = max(0.0, DEADLINE_S - (time.monotonic() - started))
        await _workout_inputs(inputs, client, results, number, sport, remaining)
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


def _wire_store() -> None:
    """Give analysis_store this module's analyzer (its worker and its re-derivation use it)."""
    analysis_store.set_analyzer(
        analysis_store.Analyzer(rules_version=str(ANALYSIS_RULES_VERSION), analyze=analyze_for_store, derive=derive),
        replace=False,
    )


_wire_store()


def approx_tokens(text: str) -> int:
    return int(math.ceil(len(text) / CHARS_PER_TOKEN))


# --- MCP tool -----------------------------------------------------------------------------------------------------


def register_tools(app: Any, get_client: Callable[[], Any], key_mode: bool = False) -> Any:
    """Register analyze_activity on upstream's (filtered) app. Key mode reads the activity's FIT file instead
    of Garmin's splits."""

    @app.tool()
    @mcp2_compat.server_loop
    async def analyze_activity(activity_id: str, response_format: str = "concise") -> str:
        """One activity's intervals, sets and swim lengths, computed on the server: use it for "how was my
        swim/ride/run?" or "did I hit my intervals?" instead of reading splits.

        Reps against the planned workout's own targets (% of the target's middle, in range / near / off), sets
        (mean, spread, fade, HR drift); for a pool swim, lengths classed normal, drill, rest or fins_suspected
        (the server's guess from speed and strokes: say fins may have been used), with times, strokes and SWOLF
        per 25 m. Also the threshold used and the context Garmin shares (last night's sleep, readiness, the day
        before's activities). With the athlete's log_feedback record for it, a "feedback" block: rpe, sRPE and
        felt_harder_than_usual (rated harder than their usual for such sessions; an effort note, nothing more).
        Explain its numbers; do not recompute them. A value in "missing" is missing: say so.

        A set's pct is its mean as a % of the middle of the target range (100 = the middle), not a distance from
        the range; fade_pct is the first rep minus the last, in % of the first (positive: the last was lower or
        slower); hr_drift is the last minus the first. A swim set has seconds only: spread_s, and fade_s, the last
        minus the first (positive: slower). first_lap and last_lap are lap numbers. A swim length's number is its
        n (each "lengths" row with detailed, and swim.fins_suspected), rest lengths counted: quote n as given and
        never count lengths yourself. Give these as returned; add no percentage of your own.

        Args:
            activity_id: Garmin activity id (from get_activities or get_activities_by_date).
            response_format: concise (sets and totals) or detailed (adds every rep or length, with its n).
        """
        try:
            inputs, fmt = await build_inputs(get_client(), activity_id, response_format, key_mode=key_mode)
        except (sc.BadArgument, sc.SystemicFailure) as exc:
            return f"Error: {exc}"
        except sc.NoData:
            return NO_ACTIVITY_TEXT
        sink: Dict[str, Any] = {}
        result = analysis_from(inputs, fmt, sink)
        await store_analysis(inputs, sink)
        return sc.compact_json(result)

    return app
