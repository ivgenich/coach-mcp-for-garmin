"""Garmin workout DTOs for the plan's sessions: raw dicts with upstream's verified ids.

The plan engine (plan_engine) describes each session as steps (distance or time, a pace band in m/s). This
module turns one session into the JSON Garmin's workout service takes, with the ids upstream garmin_mcp
verified (garmin_mcp/workouts.py: END_CONDITION_TYPE_IDS lap.button=1, time=2, distance=3, iterations=7;
KNOWN_TARGET_TYPE_IDS no.target=1, pace.zone=6; sport running=1), not garminconnect's pydantic models (their
ids are wrong at 0.3.2). Stage 1 writes nothing to Garmin: the DTOs back the preview's "window" (the text is
rendered from the exact DTOs a later commit would send) and two runtime checks:

- dto_valid: upstream's own checks (_normalize_workout_steps, _validate_end_condition_steps,
  _validate_target_type_steps) pass on every DTO, and the normalisation changes nothing;
- cross_engine: every session daily_status.classify_workout calls hard or long (through upstream's
  _curate_workout_details, as get_daily_status reads a calendar workout) is on a day the plan marks hard or
  long, so the plan and the daily report agree on what a hard day is (one direction only).

Pace targets carry the slower speed in targetValueOne and the faster in targetValueTwo; the order Garmin
expects is not verified yet (docs/training-plan.md, "Garmin facts"), and the classifier uses the midpoint.
Upstream is imported lazily: without it the checks answer "skipped" and say so.

v4 (1.2.0): a session's sport picks the workout's sportType (SPORTS). A ride (plan_bike) has timed steps with a
% FTP target (power.zone, id 2, low % in targetValueOne, high in targetValueTwo, targetValueUnit percent), a
cycling heart-rate zone (heart.rate.zone, id 4, zoneNumber) or none; spike S1 read such a workout back from
Garmin unchanged (docs/training-plan.md, "Garmin facts"). Absolute watts (id 6 power.between) come back as
pace.zone and are never written.

Every sport takes one path (workout_dto): a session's sport is its "sport" field, else its key's slot (session_sport:
"-bike" a ride, "-swim" a swim, "-brick" a run). A swim adds S1's pool fields and strokeType free; a brick is two
workouts on one day, the ride ("-bike") and a running workout named "Brick run" ("-brick"). The JSON of runs, rides
and swims is the same as before the paths were folded (test_plan_dto pins it with the S1 fixtures).
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import daily_status as ds
import plan_sports

RUNNING: Dict[str, Any] = {"sportTypeId": 1, "sportTypeKey": "running"}
# v4: a session's sport -> Garmin's sportType (swimming is 4 in Garmin's workout service, not garminconnect's 3)
SPORTS: Dict[str, Tuple[int, str]] = {"run": (1, "running"), "bike": (2, "cycling"), "swim": (4, "swimming")}
STEP_TYPES: Dict[str, Tuple[int, str]] = {
    "warmup": (1, "warmup"), "cooldown": (2, "cooldown"), "interval": (3, "interval"),
    "recovery": (4, "recovery"), "rest": (5, "rest"), "repeat": (6, "repeat"),
}
END_CONDITIONS: Dict[str, int] = {"lap.button": 1, "time": 2, "distance": 3, "iterations": 7}
NO_TARGET: Dict[str, Any] = {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"}
PACE_TARGET: Dict[str, Any] = {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "pace.zone"}
POWER_TARGET: Dict[str, Any] = {"workoutTargetTypeId": 2, "workoutTargetTypeKey": "power.zone"}
HR_ZONE_TARGET: Dict[str, Any] = {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"}
PERCENT_UNIT: Dict[str, Any] = {"unitKey": "percent"}
NAME_PREFIX = "Coach"
ROLE_LABELS = {"easy": "Easy", "strides": "Easy + strides", "long": "Long run", "threshold": "Threshold",
               "intervals": "Intervals", "mp": "Marathon pace"}
# a race-pace session of a race other than the marathon (a half's "mp" role): plan_engine's structure text names
# its band "race pace" (plan_engine.mp_label), and the workout is named for it, not "Marathon pace" (1.2.0 app test)
RACE_PACE_LABEL = "Race pace"
# a run that is not the A race (a triathlon's run leg, runs beside another sport's race): the band is named by the
# standalone race whose pace it is (plan_engine.leg_pace_label), and so is the workout (release review RL-3)
LEG_PACE_WORKOUT_LABELS = (("standalone race pace", "Standalone race pace"),
                           ("standalone marathon pace", "Standalone marathon pace"),
                           ("half-marathon pace", "Half-marathon pace"), ("10K pace", "10K pace"),
                           ("5K pace", "5K pace"), ("race pace", RACE_PACE_LABEL))


def _mp_band_name(session: Mapping[str, Any]) -> Optional[str]:
    """The workout name of an "mp" run whose structure text names its band other than "mp"
    (LEG_PACE_WORKOUT_LABELS), else None (a marathon's: "Marathon pace")."""
    text = " " + str(session.get("structure") or "") + " "
    for band, name in LEG_PACE_WORKOUT_LABELS:
        if any(f" {band}{end}" in text for end in (" ", ",")):
            return name
    return None
# v4: the workout names of another sport's sessions (by sport, then role), and its fallback name
SPORT_ROLE_LABELS: Dict[str, Dict[str, str]] = {
    "bike": {"easy": "Easy ride", "long": "Long ride", "sweetspot": "Sweet spot", "threshold": "Threshold ride",
             "intervals": "Bike intervals"}}
SPORT_NAMES = {"run": "Run", "bike": "Ride", "swim": "Swim"}
# v4: a session-key slot -> its sport (plan_sports.SLOT_SPORT; None: a race slot)
SLOT_SPORTS = plan_sports.SLOT_SPORT
BRICK_LABEL = "Brick run"   # the run of a brick ("-brick" key): a running workout, the day's second session
SKIPPED = "skipped: upstream garmin_mcp is not installed"


def _upstream() -> Optional[Any]:
    try:
        from garmin_mcp import workouts
    except Exception:  # noqa: BLE001 - the stdlib test leg has no upstream
        return None
    return workouts


def _step(step: Mapping[str, Any], order: List[int], swim: bool = False) -> Dict[str, Any]:
    order[0] += 1
    kind = str(step["type"])
    type_id, type_key = STEP_TYPES[kind]
    if kind == "repeat":
        times = int(step["times"])
        out: Dict[str, Any] = {
            "type": "RepeatGroupDTO", "stepOrder": order[0], "stepType": {"stepTypeId": type_id, "stepTypeKey": type_key},
            "numberOfIterations": times, "smartRepeat": False,
            "endCondition": {"conditionTypeId": END_CONDITIONS["iterations"], "conditionTypeKey": "iterations"},
            "endConditionValue": float(times),
        }
        out["workoutSteps"] = [_step(child, order, swim) for child in step["steps"]]
        return out
    value: Optional[float]
    if "distance_m" in step:
        end, value = "distance", float(step["distance_m"])
    elif kind == "rest" and step.get("lap_button") is True and "time_s" not in step:
        end, value = "lap.button", None   # v4: a swim's rest until the lap button (S1 kept it, its value null)
    else:
        end, value = "time", float(step["time_s"])
    out = {"type": "ExecutableStepDTO", "stepOrder": order[0],
           "stepType": {"stepTypeId": type_id, "stepTypeKey": type_key},
           "endCondition": {"conditionTypeId": END_CONDITIONS[end], "conditionTypeKey": end},
           "endConditionValue": value}
    speed = step.get("speed_mps")
    power, zone = step.get("power_pct"), step.get("hr_zone")
    if isinstance(speed, (list, tuple)) and len(speed) == 2:
        out["targetType"] = dict(PACE_TARGET)
        out["targetValueOne"] = float(min(speed))
        out["targetValueTwo"] = float(max(speed))
    elif isinstance(power, (list, tuple)) and len(power) == 2:   # v4: a ride's % FTP (S1: low first, percent)
        out["targetType"] = dict(POWER_TARGET)
        out["targetValueOne"] = float(min(power))
        out["targetValueTwo"] = float(max(power))
        out["targetValueUnit"] = dict(PERCENT_UNIT)
    elif isinstance(zone, int) and not isinstance(zone, bool):   # v4: a ride's cycling heart-rate zone
        out["targetType"] = dict(HR_ZONE_TARGET)
        out["zoneNumber"] = zone
    else:
        out["targetType"] = dict(NO_TARGET)
    if swim and kind != "rest":   # spike S1: strokeType free is kept on a swim's steps
        out["strokeType"] = dict(STROKE_FREE)
    return out


# --- swim workouts (v4, step C; spike S1) -------------------------------------------------------------------------
# A pool swim as spike S1 posted and read back (docs/training-plan.md, "Garmin facts"; ext/tests/fixtures/dto/): sport
# id 4 "swimming" (garminconnect 0.3.2's 3 is wrong), poolLength and poolLengthUnit at the workout level (kept; the
# segment's read back null, so both are sent and the workout's is the one relied on), estimatedDistanceInMeters the
# sum of the distance steps, distance steps in metres in every pool (a 25 yd pool too), strokeType free on the swim
# steps, rest steps (stepTypeId 5) that end on time, pace.zone targets in m/s with the slower speed first.
SWIMMING: Dict[str, Any] = {"sportTypeId": 4, "sportTypeKey": "swimming"}
POOL_UNITS: Dict[str, Dict[str, Any]] = {"m": {"unitId": 1, "unitKey": "meter", "factor": 100.0},
                                         "yd": {"unitId": 3, "unitKey": "yard", "factor": 91.44}}
STROKE_FREE: Dict[str, Any] = {"strokeTypeId": 6, "strokeTypeKey": "free"}
SWIM_LABELS = {"easy": "Easy swim", "technique": "Technique swim", "long": "Long swim", "threshold": "Threshold swim",
               "intervals": "Swim intervals"}
SPORT_ROLE_LABELS["swim"] = SWIM_LABELS
YARD_M = 0.9144


def _is_swim(dto: Mapping[str, Any]) -> bool:
    return (dto.get("sportType") or {}).get("sportTypeKey") == "swimming"


def _pool_fields(session: Mapping[str, Any]) -> Dict[str, Any]:
    """A swim's workout-level pool (S1): poolLength and poolLengthUnit, from the session's pool (25 m when none)."""
    raw = session.get("pool")
    pool: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    unit = "yd" if pool.get("unit") == "yd" else "m"
    return {"poolLength": float(pool.get("length") or 25.0), "poolLengthUnit": dict(POOL_UNITS[unit])}


def session_slot(session: Mapping[str, Any]) -> str:
    """The session-key slot of a session ("20261206-bike" -> "bike"); "run" for a key without a known slot."""
    key = str(session.get("key") or "")
    slot = key[9:] if len(key) > 9 and key[8] == "-" else ""
    return slot if slot in SLOT_SPORTS else "run"


def session_sport(session: Mapping[str, Any]) -> str:
    """The sport of a plan session: its "sport" (written only when it is not run), else its key's slot's sport (a
    "-bike" key is a ride, "-swim" a swim, "-brick" a run), else run. A sport this module does not know is run."""
    sport = plan_sports.session_sport(session, session_slot(session))
    return sport if sport in SPORTS else "run"


def workout_dto(session: Mapping[str, Any], *, marker: Optional[str] = None) -> Dict[str, Any]:
    """The Garmin workout JSON of one plan session (plan_engine.session_json's shape, or plan_swim's for a swim).
    Names carry only the prefix and the role label: linked apps and coaches see them. `marker` (Stage 2: install
    tag, plan id, key, hash) becomes the description.

    One path for every sport (v4): the sport picks sportType (SPORTS) and the names (SPORT_ROLE_LABELS); a swim
    (spike S1) also carries its pool at the workout and the segment level, strokeType free on its non-rest steps and
    its distance in metres ("m"); the run of a brick ("-brick" key) is a running workout named "Brick run"."""
    order = [0]
    sport = session_sport(session)
    swim = sport == "swim"
    sport_id, sport_key = SPORTS[sport]
    sport_type = {"sportTypeId": sport_id, "sportTypeKey": sport_key}
    labels = SPORT_ROLE_LABELS.get(sport, ROLE_LABELS)
    if sport == "run" and session_slot(session) == "brick":
        label = BRICK_LABEL
    elif sport == "run" and session.get("role") == "mp" and _mp_band_name(session) is not None:
        label = str(_mp_band_name(session))
    else:
        label = labels.get(str(session["role"]), SPORT_NAMES[sport])
    pool = _pool_fields(session) if swim else {}
    dto: Dict[str, Any] = {
        "workoutName": f"{NAME_PREFIX} {label}",
        "sportType": dict(sport_type), **copy.deepcopy(pool),
        "workoutSegments": [{"segmentOrder": 1, "sportType": dict(sport_type), **copy.deepcopy(pool),
                             "workoutSteps": [_step(st, order, swim) for st in session["steps"]]}],
    }
    if swim:
        if session.get("m") is not None:
            dto["estimatedDistanceInMeters"] = float(session["m"])
    elif session.get("km") is not None:
        dto["estimatedDistanceInMeters"] = float(round(float(session["km"]) * 1000))
    if session.get("minutes") is not None:
        dto["estimatedDurationInSecs"] = int(session["minutes"]) * 60
    if marker:
        dto["description"] = marker
    return dto


def swim_dto(session: Mapping[str, Any], *, marker: Optional[str] = None) -> Dict[str, Any]:
    """The Garmin workout JSON of one plan swim: workout_dto with the sport set to swim (kept for callers that
    hold a swim without its "sport")."""
    return workout_dto({**session, "sport": "swim"}, marker=marker)


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def dto_hash(dto: Mapping[str, Any]) -> str:
    """SHA-256 of the DTO after upstream's normalisation (on a copy: it changes its input), 64 hex."""
    data = copy.deepcopy(dict(dto))
    wk = _upstream()
    if wk is not None:
        wk._normalize_workout_steps(data)
    return hashlib.sha256(canonical(data).encode("ascii")).hexdigest()


def validate(dto: Mapping[str, Any]) -> Optional[List[str]]:
    """Upstream's checks on a copy: [] when they pass and normalising changed nothing, else the problems
    (fixed texts, no values); None without upstream."""
    wk = _upstream()
    if wk is None:
        return None
    data = copy.deepcopy(dict(dto))
    problems = []
    try:
        wk._normalize_workout_steps(data)
        wk._validate_end_condition_steps(data)
        wk._validate_target_type_steps(data)
    except ValueError as exc:
        problems.append(f"upstream check failed: {type(exc).__name__}")
    if data != dict(dto):
        problems.append("upstream normalisation changed the workout")
    return problems


# The step values dto_valid accepts (upstream checks only ids and keys): a distance step 1 m to 50 km, a timed
# step 1 s to 6 h, a repeat 1 to 50 times with steps in it, a pace target with 0 < slower < faster speed inside
# the plan engine's speed limits.
MAX_STEP_M = 50_000.0
MAX_STEP_S = 6 * 3600.0
MAX_REPEATS = 50
MIN_FTP_PCT = 30.0   # v4: a ride's % FTP target stays inside these
MAX_FTP_PCT = 150.0


def step_value_problems(dto: Mapping[str, Any]) -> List[str]:
    """The DTO's steps with values a workout cannot run (fixed texts, no values): [] when all are sane."""
    import plan_engine as pe   # lazily, as selfcheck(): plan_engine stays free of this module

    lo_lim, hi_lim = (float(x) for x in pe.RULES["speed_limits_mps"])
    if _is_swim(dto):   # a swim's speeds (v4): plan_swim's limits
        import plan_swim
        lo_lim, hi_lim = (float(x) for x in plan_swim.SWIM_RULES["speed_limits_mps"])
    problems: List[str] = []

    def num(v: Any) -> Optional[float]:
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    def walk(steps: Any) -> None:
        if not isinstance(steps, list) or not steps:
            problems.append("a workout or repeat without steps")
            return
        for st in steps:
            if not isinstance(st, dict):
                problems.append("a step that is not an object")
                continue
            end = (st.get("endCondition") or {}).get("conditionTypeKey")
            value = num(st.get("endConditionValue"))
            if st.get("type") == "RepeatGroupDTO":
                n = num(st.get("numberOfIterations"))
                if n is None or not 1 <= n <= MAX_REPEATS or n != int(n):
                    problems.append("a repeat count outside 1-50")
                walk(st.get("workoutSteps"))
                continue
            limit = {"distance": MAX_STEP_M, "time": MAX_STEP_S}.get(str(end))
            if end == "lap.button" and (st.get("stepType") or {}).get("stepTypeKey") == "rest" and _is_swim(dto):
                pass   # v4: a swim's rest until the lap button (S1), no value
            elif limit is None:
                problems.append("a step that ends neither by distance nor by time")
            elif value is None or not 1.0 <= value <= limit:
                problems.append(f"a {end} step outside 1-{int(limit)}")
            target = (st.get("targetType") or {}).get("workoutTargetTypeKey")
            if target == "pace.zone":
                one, two = num(st.get("targetValueOne")), num(st.get("targetValueTwo"))
                if one is None or two is None or not lo_lim <= one < two <= hi_lim:
                    problems.append("a pace target not slower < faster within the speed limits")
            elif target == "power.zone":   # v4: % FTP, low < high, inside MIN_FTP_PCT-MAX_FTP_PCT, in percent
                one, two = num(st.get("targetValueOne")), num(st.get("targetValueTwo"))
                if one is None or two is None or not MIN_FTP_PCT <= one < two <= MAX_FTP_PCT \
                        or (st.get("targetValueUnit") or {}).get("unitKey") != "percent":
                    problems.append("a power target not low < high % FTP within 30-150")
            elif target == "heart.rate.zone":
                z = num(st.get("zoneNumber"))
                if z is None or z != int(z) or not 1 <= z <= 5:
                    problems.append("a heart-rate zone outside 1-5")

    walk([s for seg in dto.get("workoutSegments") or [] if isinstance(seg, dict)
          for s in seg.get("workoutSteps") or []] or None)
    return problems


def classify(dto: Mapping[str, Any], athlete: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """daily_status.classify_workout of the DTO as get_daily_status would read it from the calendar; None
    without upstream."""
    wk = _upstream()
    if wk is None:
        return None
    curate: Callable[[Dict[str, Any]], Dict[str, Any]] = wk._curate_workout_details
    curated = curate(copy.deepcopy(dict(dto)))
    entry = {"workoutName": dto.get("workoutName"),
             "workoutType": str((dto.get("sportType") or {}).get("sportTypeKey") or "running"),
             "estimatedDurationInSecs": dto.get("estimatedDurationInSecs"),
             "estimatedDistanceInMeters": dto.get("estimatedDistanceInMeters")}
    return ds.classify_workout(entry, curated, athlete=dict(athlete))


def _pace_100m(speed_mps: Any, unit_m: float = 1.0) -> str:
    """m/s -> "m:ss" per 100 m (per 100 yd with unit_m YARD_M)."""
    seconds = int(round(100.0 * unit_m / float(speed_mps)))
    return f"{seconds // 60}:{seconds % 60:02d}"


def _fmt_step(step: Mapping[str, Any], work: str = "run", yards: Optional[bool] = None) -> str:
    """One step as text: `work` names a work step (run, ride, swim); yards None: not a swim (km, min/km), else a
    swim in its pool's unit and min per 100 of it (100 yd in a yard pool, owner's second live test F10)."""
    if step.get("type") == "RepeatGroupDTO":
        inner = ", ".join(_fmt_step(s, work, yards) for s in step.get("workoutSteps") or [])
        return f"{int(step.get('numberOfIterations') or 1)} x ({inner})"
    end = (step.get("endCondition") or {}).get("conditionTypeKey")
    value = float(step.get("endConditionValue") or 0)
    if end == "lap.button":
        size = "until lap button"
    elif yards is not None and end == "distance":
        size = f"{int(round(value / YARD_M))} yd" if yards else f"{int(round(value))} m"
    else:
        size = (f"{value / 1000:.1f} km" if value >= 1000 else f"{int(value)} m") if end == "distance" else (
            f"{int(value) // 60} min" if value >= 300 and int(value) % 60 == 0 else f"{int(value)} s")
    kind = (step.get("stepType") or {}).get("stepTypeKey") or "run"
    kind = work if kind == "interval" else kind
    text = f"{size} {kind}"
    lo, hi = step.get("targetValueOne"), step.get("targetValueTwo")
    target = (step.get("targetType") or {}).get("workoutTargetTypeKey")
    if target == "pace.zone" and lo and hi:
        unit_m, per = (YARD_M, "100 yd") if yards else (1.0, "100 m")
        text += (f" at {_pace_100m(hi, unit_m)}-{_pace_100m(lo, unit_m)}/{per}" if yards is not None
                 else f" at {ds.pace_min_km(hi)}-{ds.pace_min_km(lo)}/km")
    elif target == "power.zone" and lo and hi:
        text += f" at {int(lo)}-{int(hi)}% FTP"
    elif target == "heart.rate.zone" and step.get("zoneNumber"):
        text += f" in HR zone {int(step['zoneNumber'])}"
    return text


def render(dto: Mapping[str, Any]) -> str:
    """One line from the DTO itself: '<name>: 2.0 km warmup at 5:25-6:11/km, 3 x (...)'; a swim in metres and
    min/100 m (yards and min/100 yd in a yard pool)."""
    steps = [s for seg in dto.get("workoutSegments") or [] for s in seg.get("workoutSteps") or []]
    work = {"cycling": "ride", "swimming": "swim"}.get(str((dto.get("sportType") or {}).get("sportTypeKey")), "run")
    yards = ((dto.get("poolLengthUnit") or {}).get("unitKey") == "yard") if _is_swim(dto) else None
    return f"{dto.get('workoutName')}: " + ", ".join(_fmt_step(s, work, yards) for s in steps)


def session_dtos(plan: Mapping[str, Any]) -> List[Tuple[Mapping[str, Any], Dict[str, Any]]]:
    """(session, its DTO) for every run of the plan answer (the races are not workouts)."""
    out = []
    for week in plan.get("weeks") or []:
        for s in week.get("sessions") or []:
            if s.get("role") in ("race", "b_race") or not s.get("steps"):
                continue
            out.append((s, workout_dto(s)))
    return out


def check_plan(plan: Mapping[str, Any], lt_speed_mps: Optional[float],
               ftp_w: Optional[int] = None) -> List[Dict[str, Any]]:
    """The dto_valid and cross_engine invariants of a plan answer: [{id, ok, detail}]."""
    pairs = session_dtos(plan)
    bad: List[str] = []
    cross: List[str] = []
    if _upstream() is None:
        return [{"id": "dto_valid", "ok": True, "detail": SKIPPED},
                {"id": "cross_engine", "ok": True, "detail": SKIPPED}]
    athlete = {"lt_speed_mps": lt_speed_mps, "lt_hr": None, "ftp_w": ftp_w}
    for s, dto in pairs:
        problems = (validate(dto) or []) + step_value_problems(dto)
        if problems:
            bad.append(f"{s['key']}: {problems[0]}")
        c = classify(dto, athlete) or {}
        if (c.get("hard") or c.get("long")) and not s.get("hard_or_long"):
            cross.append(f"{s['key']}: the daily report would call it {'hard' if c.get('hard') else 'long'}")
    return [{"id": "dto_valid", "ok": not bad, "detail": "; ".join(bad[:5])},
            {"id": "cross_engine", "ok": not cross, "detail": "; ".join(cross[:5])}]


def selfcheck() -> None:
    """Fail at Docker build time if upstream's ids, validators or curation changed: the sample plan's DTOs
    pass upstream's checks unchanged and the daily classifier agrees with the plan's hard days."""
    import plan_engine as pe
    from garmin_mcp import workouts

    if (workouts.END_CONDITION_TYPE_IDS.get("time"), workouts.END_CONDITION_TYPE_IDS.get("distance"),
            workouts.END_CONDITION_TYPE_IDS.get("lap.button"), workouts.END_CONDITION_TYPE_IDS.get("iterations")) \
            != (2, 3, 1, 7):
        raise RuntimeError("plan_dto: upstream END_CONDITION_TYPE_IDS changed")
    if "pace.zone" not in workouts.KNOWN_TARGET_TYPE_IDS.get(6, ()) or \
            "no.target" not in workouts.KNOWN_TARGET_TYPE_IDS.get(1, ()):
        raise RuntimeError("plan_dto: upstream KNOWN_TARGET_TYPE_IDS changed")
    import datetime as dt

    inputs = pe.PlanInputs(race_date=dt.date(2028, 2, 25), goal_time_s=3 * 3600 + 52 * 60,
                           b_races=(pe.BRace(dt.date(2028, 1, 28), "tri_half"),))
    snap = pe.sample_snapshot()
    plan = pe.plan_answer(pe.build_plan(inputs, snap, what_if_runs=False))
    failed = [c for c in check_plan(plan, snap.lt_speed_mps) if not c["ok"]]
    if failed:
        raise RuntimeError("plan_dto: " + ", ".join(c["id"] for c in failed) + " fails on the sample plan")
    # v4: the bike targets (power.zone 2, heart.rate.zone 4) and the sport ids (cycling 2, swimming 4, spike S1)
    if "power.zone" not in workouts.KNOWN_TARGET_TYPE_IDS.get(2, ()) or \
            "heart.rate.zone" not in workouts.KNOWN_TARGET_TYPE_IDS.get(4, ()):
        raise RuntimeError("plan_dto: upstream KNOWN_TARGET_TYPE_IDS changed")
    if SPORTS["bike"] != (2, "cycling") or SPORTS["swim"] != (4, "swimming"):
        raise RuntimeError("plan_dto: the sport ids changed")
    import plan_bike as pb

    bike_inputs = pe.PlanInputs(race_date=dt.date(2028, 4, 15), sport="bike", race_distance="custom",
                                distance_m=160000.0, plan_sports=("bike",))
    bike_snap = pb.sample_snapshot(dt.date(2027, 11, 24), (5.5, 6.0, 5.0, 6.5, 5.8, 6.2, 5.6, 6.4), 3.5, ftp_w=245,
                                   loads={})
    bike = pe.plan_answer(pe.build_plan(bike_inputs, bike_snap, what_if_runs=False))
    failed = [c for c in check_plan(bike, None, bike_snap.ftp_w) if not c["ok"]]
    if failed:
        raise RuntimeError("plan_dto: " + ", ".join(c["id"] for c in failed) + " fails on the sample bike plan")
