"""analyze_activity's stored analyses (ANALYSIS_STORE=on): the extract, the answer re-derived from it
and the trend numbers."""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

import analysis_store
import status_common as sc

from analyze_activity.rules import TREND_SWIM_EFFORTS_M, _STROKES
from analyze_activity.laps import _nonneg, _pos, activity_facts
from analyze_activity.legs import is_multisport
from analyze_activity.reps import rep_target
from analyze_activity.swim import best_normal_s, normal_stats
from analyze_activity.answer import analysis_from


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
    steady, multisport = _one_work_step(steps), is_multisport(a)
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
            "sport": "other" if multisport else facts["sport"],
            "date": facts["date"],
            "type": "multi_sport" if multisport else facts["type"],  # a parent known only by Garmin's mark, too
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
    them, "scaled": the targets were set for another FTP}."""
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
    return {
        "swim": swim,
        "swim_best": swim_best,
        "sets": sets,
        "interval_sets": gaps,
        "scaled": bool(sink.get("scaled")),
    }
