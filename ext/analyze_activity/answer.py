"""analyze_activity's answer: the thresholds, the context, the feedback block and analysis_from."""

from __future__ import annotations

import datetime as dt
import math
import re
import statistics
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import daily_status as ds
import garmin_lists as gl
import status_common as sc

from analyze_activity.rules import (
    ANALYSIS_RULES_VERSION,
    Missing,
    RULES,
    SCALED_TEXT,
    _RULES_FEEL,
    _RULES_INTERVALS,
    _RULES_SCALED,
    _RULES_STEP_ORDER,
    _RULES_SWIM,
)
from analyze_activity.laps import _date10, _load, _miss, _pos, _r, activity_facts, match_steps, type_unreadable
from analyze_activity.legs import is_multisport, legs_part
from analyze_activity.reps import intervals, scaled_share, without_verdicts
from analyze_activity.swim import _pool_m, swim_block, swim_set_rows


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
        secs = _pos(dto.get("sleepTimeSeconds"))
        out["sleep"] = {
            "date": day,
            "hours": round(secs / 3600.0, 1) if secs else None,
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
    prev = gl.activity_items(raw["previous"]) if raw.get("previous") is not None else None
    if not isinstance(prev, list) or not all(isinstance(a, dict) for a in prev):
        _miss(
            missing, "context.previous_day", raw.get("previous_why") or "the day before's activities could not be read"
        )
    else:
        loads = [_load(a.get("activityTrainingLoad")) for a in prev]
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
    flags: List[str],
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
    share = scaled_share(laps, steps, ftp) if linked and sport == "bike" else None
    if share is not None:
        without_verdicts(reps, sets)
        if sink is not None:
            sink["scaled"] = True
        workout["power_share_pct"] = share
        flags.append("targets_scaled_suspected")
        used.update({k: RULES[k] for k in _RULES_SCALED})
        _miss(missing, "reps.pct", SCALED_TEXT.format(share=share))
    if sink is not None:
        sink.update(steps=steps if linked else [None] * len(laps), ftp=ftp, sets=sets)
    used.update({k: RULES[k] for k in _RULES_INTERVALS})
    if how == "lap_order":
        used.update({k: RULES[k] for k in _RULES_STEP_ORDER})
    out["sets"] = sets
    out["reps"] = {
        "count": len(reps),
        "in_sets": sum(1 for r in reps if r["set"] is not None),
        "bands": {b: sum(1 for r in reps if r["band"] == b) for b in ("in_range", "near", "off")}
        if linked and share is None
        else None,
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
    if type_unreadable(inputs.get("activity")):
        _miss(
            missing, "activity.type", "Garmin sent an activity type that could not be read, so the sport is not known"
        )
    used: Dict[str, Any] = {}
    thresholds = thresholds_block(sport, inputs.get("thresholds") or {}, missing)
    ftp = sc.num(sc.dig(thresholds, "ftp_w", "value"))
    detail: List[Dict[str, Any]] = []
    workout: Dict[str, Any] = {"linked": False, "match": None}
    if is_multisport(inputs.get("activity")):
        out["sets"] = []
        legs = legs_part(inputs, missing)
        if legs is not None:
            out["legs"] = legs
    elif not isinstance(laps, list):
        _miss(missing, "laps", inputs.get("laps_why") or "Garmin gave no laps for this activity")
        out["sets"] = []
    elif sport == "swim" and facts["pool"]:
        detail = _swim_part(out, laps, inputs, missing, flags, sink)
        used.update({k: RULES[k] for k in _RULES_SWIM})
        if inputs.get("workout") is not None:
            workout = {"linked": True, "match": None}
            _miss(missing, "workout.steps", "a swim's sets are read from its laps and lengths, not matched to steps")
    else:
        detail, workout = _interval_part(out, laps, inputs, sport, ftp, missing, used, flags, sink)
    if workout["linked"] and inputs.get("planned_date"):
        workout["planned_date"] = inputs["planned_date"]
    if workout["linked"] and inputs.get("workout_source"):
        workout["source"] = inputs["workout_source"]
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
