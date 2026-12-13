"""Race pacing (plan_engine, rules v2, item 13): race_pacing.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Tuple

from plan_engine.rules import km, pace_text
from plan_engine.planners import hms
from plan_engine.inputs import PlanInputs, Snapshot
from plan_engine.paces import race_prediction


# --- race pacing (rules v2, item 13) --------------------------------------------------------------------------


def race_pacing(
    inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any], warnings: List[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """Per-segment paces for the A race on its course, at the goal time (else Garmin's prediction): each
    climb slower by 3% per 1% of its average grade, the rest of the course (flat or rolling) at one pace,
    so the whole course takes the goal time scaled to the course length. None without a course_id."""
    if inputs.course_id is None and snap.course is None:
        return None
    rp = rules["race_pacing"]
    out: Dict[str, Any] = {
        "course_id": inputs.course_id,
        "rules": {k: rp[k] for k in sorted(rp)},
        "segments": [],
        "missing": [],
    }
    course = snap.course
    goal = inputs.goal_time_s or race_prediction(inputs, snap)
    if course is None or course.distance_m <= 0:
        out["missing"].append("course")
        return out
    if not goal:
        out["missing"].append("goal_time")
        return out
    race_m = float(inputs.race_m)
    total_m = float(course.distance_m)
    if abs(total_m - race_m) / race_m > float(rp["course_distance_tolerance"]):
        warnings.append(
            {
                "id": "course_distance_mismatch",
                "dates": [inputs.race_date.isoformat()],
                "detail": f"the course is {km(total_m)} km, the race {km(race_m)} km: paced over the "
                f"course at the goal pace",
            }
        )
    k = float(rp["uphill_slowdown_per_grade_pct"])
    target_s = goal * total_m / race_m
    parts: List[Tuple[float, float, Optional[float], float]] = []  # (from m, to m, grade %, gain m)
    at = 0.0
    for c in sorted(course.climbs, key=lambda x: (x.start_m, x.end_m)):
        lo, hi = max(at, float(c.start_m)), min(total_m, float(c.end_m))
        if hi - lo < 1.0:
            continue
        if lo > at:
            parts.append((at, lo, None, 0.0))
        grade = max(0.0, float(c.gain_m)) / (float(c.end_m) - float(c.start_m)) * 100.0
        parts.append((lo, hi, grade, float(c.gain_m) * (hi - lo) / (float(c.end_m) - float(c.start_m))))
        at = hi
    if at < total_m:
        parts.append((at, total_m, None, 0.0))
    effort = sum((hi - lo) * (1.0 + k * (g or 0.0)) for lo, hi, g, _ in parts)
    flat = effort / target_s  # m/s on the flat
    clock = 0.0
    for lo, hi, g, gain in parts:
        speed = flat / (1.0 + k * (g or 0.0))
        start = int(round(clock))
        clock += (hi - lo) / speed
        # each segment's time is the rounded clock at its end minus at its start: they add up to the finish
        seg: Dict[str, Any] = {
            "from_km": round(lo / 1000.0, 2),
            "to_km": round(hi / 1000.0, 2),
            "kind": "flat" if g is None else "climb",
            "pace": pace_text(speed),
            "time_s": int(round(clock)) - start,
            "at": hms(int(round(clock))),
        }
        if g is not None:
            seg["grade_pct"] = round(g, 1)
            seg["gain_m"] = int(round(gain))
        out["segments"].append(seg)
    out.update(
        {
            "course_km": km(total_m),
            "goal_time": hms(int(goal)),
            "goal_pace": pace_text(race_m / goal),
            "flat_pace": pace_text(flat),
            "finish": hms(int(round(clock))),
        }
    )
    return out
