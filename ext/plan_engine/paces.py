"""The race and its paces (plan_engine, rules 5 and 8): the distance's own rules, Garmin's race predictions, the
goal bounds, the pace bands, the race pace, the plan's Context (context()) and check_inputs.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
from typing import Any, Dict, List, Mapping, Optional, Tuple

from plan_engine.rules import (
    B_RACE_KINDS,
    DISTANCES,
    km,
    MAX_EASY_BAND_SLOWDOWN,
    Meters,
    MetersPerSecond,
    OVERRIDE_KINDS,
    pace_text,
    PlanError,
    PREDICTION_DISTANCES,
    RACE_DISTANCES,
    RULES,
    TEXT_B_RACE_KIND,
    WEEKDAYS,
)
from plan_engine.sessions import Paces
from plan_engine.planners import _planner, by_distance, hms, long_run_weekday, mp_label, multisport, rules_for
from plan_engine.inputs import FixedSession, PlanInputs, Snapshot
from plan_engine.weeks import Context


def race_prediction(inputs: PlanInputs, snap: Snapshot) -> Optional[int]:
    """Garmin's predicted time (s) for the A race: its own prediction for a preset distance; for a custom
    distance, and for a 5K or 10K without its own, the nearest prediction (by distance ratio) converted by
    Riegel's formula, whole seconds. None without one."""
    if inputs.race_distance != "custom":
        own = snap.prediction(inputs.race_distance)
        if own or inputs.race_distance not in ("5k", "10k"):
            return own
    d = float(inputs.race_m)
    if d <= 0:
        return None
    options = sorted(
        (abs(math.log(d / float(PREDICTION_DISTANCES[n]))), n, t)
        for n, t in snap.prediction_s
        if n in PREDICTION_DISTANCES and t
    )
    if not options:
        return None
    _gap, name, t = options[0]
    exp = float(RULES["pace_anchors"]["riegel_exponent"])
    return int(round(t * (d / float(PREDICTION_DISTANCES[name])) ** exp))


def goal_bounds(inputs: PlanInputs, rules: Mapping[str, Any] = RULES) -> Tuple[int, int]:
    """The goal times (s) check_inputs accepts for the race distance (rules "goal_time_s")."""
    g = rules["goal_time_s"]
    if inputs.race_distance == "custom":
        lo_pace, hi_pace = (float(x) for x in g["custom_s_per_km"])
        race_km = float(inputs.race_m) / 1000.0
        lo, hi = int(round(lo_pace * race_km)), int(round(hi_pace * race_km))
    else:
        lo, hi = (int(x) for x in g[inputs.race_distance])
    return lo, min(hi, int(g["max_s"]))


def prediction_speed(snap: Snapshot, name: str, rules: Mapping[str, Any]) -> Optional[float]:
    """Garmin's predicted race speed (m/s) for `name` (5k, 10k, half, marathon); a missing 5K or 10K converted
    from the other one by Riegel's formula, a missing half from the 10K (or the 5K). None without them."""
    exp = float(rules["pace_anchors"]["riegel_exponent"])

    def own(n: str) -> Optional[float]:
        t = snap.prediction(n)
        return float(PREDICTION_DISTANCES[n]) / t if t else None

    v = own(name)
    if v is not None:
        return v
    sources = {"5k": ("10k",), "10k": ("5k",), "half": ("10k", "5k"), "marathon": ("half",)}.get(name, ())
    for src in sources:
        sv = own(src)
        if sv is not None:
            return riegel_speed(sv, float(PREDICTION_DISTANCES[src]), float(PREDICTION_DISTANCES[name]), exp)
    return None


def riegel_speed(speed: float, from_m: float, to_m: float, exponent: float) -> float:
    """The speed over to_m equivalent to `speed` over from_m: t2 = t1 x (d2/d1)^exponent."""
    return float(speed * (from_m / to_m) ** (exponent - 1.0))


def anchored_bands(
    lt: Optional[MetersPerSecond],
    snap: Snapshot,
    rules: Mapping[str, Any],
    warnings: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Tuple[float, float]]:
    """The bands Garmin's predictions anchor (rules "pace_anchors"), only those they change; empty without an
    LT speed (LT multiples then). Easy and long: fractions of the marathon's corrected-goal speed (from the
    marathon prediction, or the half's by Riegel). With a 5K or 10K prediction, intervals: the 5K pace to its
    3K equivalent, never faster. Threshold: the LT band, moved down when its fast end is faster than the 10K
    pace until its fast end is the 10K pace, never faster; its slow end then no slower than the half-marathon
    pace. When the moved band's slow end falls under threshold_min_of_lt x LT (the floor that keeps it hard
    for get_daily_status), the 10K bound wins: the band narrows to that floor (at most to half its width), or
    keeps its width under it, and `warnings` gets threshold_anchor_conflict."""
    pa = rules["pace_anchors"]
    exp = float(pa["riegel_exponent"])
    out: Dict[str, Tuple[float, float]] = {}
    if lt is None:
        return out
    v_m = prediction_speed(snap, "marathon", rules)
    if v_m is not None:
        # the marathon's corrected goal, as feasibility's: the prediction, or the 0.93 x LT time when slower
        m = float(DISTANCES["marathon"])
        corrected_of_lt = float(rules["feasibility"]["marathon"]["corrected_of_lt"])
        v = m / (math.ceil(max(m / v_m, m / (corrected_of_lt * lt)) / 60.0) * 60.0)
        for name in ("easy", "long"):
            f_lo, f_hi = (float(x) for x in pa[f"{name}_of_marathon"])
            out[name] = (v * f_lo, v * f_hi)
    v5k = prediction_speed(snap, "5k", rules)
    if v5k is None:
        return out
    slow_m, fast_m = (float(x) for x in pa["intervals_m"])
    t_lo, t_hi = (float(x) for x in rules["bands_of_lt"]["threshold"])
    low, high = lt * t_lo, lt * t_hi
    v10k = min(prediction_speed(snap, "10k", rules) or v5k, v5k)  # a 10K pace never faster than the 5K
    if high > v10k:
        width = t_lo / t_hi
        low, high = v10k * width, v10k
        floor = float(pa["threshold_min_of_lt"]) * lt
        if floor > low:
            # the floor and the 10K anchor conflict: rule 5's bound (never faster than the 10K pace) wins
            narrowest = v10k * (1.0 - (1.0 - width) / 2.0)
            low = min(floor, narrowest)
            if warnings is not None:
                kept = (
                    f"narrowed to {pace_text(high)}-{pace_text(low)}/km, its slow end at "
                    f"{round(low / lt * 100)}% of threshold speed"
                    if low >= floor - 1e-9
                    else f"{pace_text(high)}-{pace_text(low)}/km, its middle at "
                    f"{round((low + high) / 2 / lt * 100)}% of threshold speed: get_daily_status may not "
                    f"call it hard"
                )
                # app test 8h: it is Garmin's 10K prediction, whatever the race (a 15 km race's warning read
                # "the 10K pace" like a 10K plan's)
                src = (
                    "Garmin's 10K prediction pace"
                    if snap.prediction("10k")
                    else "the 10K pace from Garmin's 5K prediction"
                )
                warnings.append(
                    {
                        "id": "threshold_anchor_conflict",
                        "dates": [],
                        "detail": f"{src} {pace_text(v10k)}/km is slower than "
                        f"{round(float(pa['threshold_min_of_lt']) * 100)}% of the lactate "
                        f"threshold {pace_text(lt)}/km allows a full threshold band: the band "
                        f"is {kept}",
                    }
                )
        v_half = prediction_speed(snap, "half", rules)
        if v_half is not None and low < v_half < high:
            low = v_half
        out["threshold"] = (low, high)
    # never faster than the 3K equivalent; the threshold band's fast end is at most the 10K pace, slower than
    # the 5K pace, so the intervals stay above it
    out["intervals"] = (riegel_speed(v5k, 5000.0, slow_m, exp), riegel_speed(v5k, 5000.0, fast_m, exp))
    return out


def realistic_goal_s(inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any]) -> Optional[int]:
    """The race time a plan without a goal paces its race from: the slower of Garmin's prediction and the
    distance at corrected_of_lt x the LT speed, up to the whole minute (the easy and long bands' marathon
    estimate too). None without either."""
    f = rules["feasibility"][inputs.rules_distance]
    dist = inputs.race_m
    pred = race_prediction(inputs, snap)
    options = [float(pred)] if pred else []
    if snap.lt_speed_mps is not None:
        options.append(dist / (float(f["corrected_of_lt"]) * snap.lt_speed_mps))
    return int(math.ceil(max(options) / 60.0) * 60) if options else None


def corrected_goal_s(inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any]) -> Optional[int]:
    """Feasibility's corrected goal. With a goal: the fastest goal that passes every goal check (accepted_speed:
    goal_vs_threshold and goal_vs_prediction, so goal_unrealistic too), up to the whole minute, so never faster
    than the checks allow; an out-of-reach goal races at it (marathon_pace). App test 8g: it was the prediction
    (or the 0.93 x LT time) rounded up, slower than goals feasibility called feasible (a 10K corrected to its
    prediction beside an accepted goal 30 s faster). Without a goal: realistic_goal_s. None when neither is known."""
    if inputs.goal_time_s:
        v = accepted_speed(inputs, snap, rules)
        if v:
            return int(math.ceil(float(inputs.race_m) / v / 60.0 - 1e-9) * 60)
    return realistic_goal_s(inputs, snap, rules)


def corrected_source(inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any], corrected: int) -> str:
    """What a plan without a goal takes its race pace from (corrected_goal_s), named for the warnings: "Garmin's
    prediction 3:45:00" ("Garmin's prediction 3:44:20, rounded up to 3:45:00" off the whole minute: the paces
    use the whole minute), or "0.93 x the lactate threshold speed (3:52:00)" when that is slower. 1.2.0 live test:
    the warnings said "the corrected goal H:MM:SS" when no goal was given (feasibility answers no corrected goal
    then), in a triathlon's run leg too."""
    pred = race_prediction(inputs, snap)
    if pred and int(math.ceil(float(pred) / 60.0) * 60) >= corrected:
        # app test 6f: the prediction as Garmin gives it, and the whole minute the paces use beside it (it said
        # "Garmin's prediction" with the value rounded up, a time Garmin never gave)
        return (
            f"Garmin's prediction {hms(pred)}"
            if pred == corrected
            else f"Garmin's prediction {hms(pred)}, rounded up to {hms(corrected)}"
        )
    f = rules["feasibility"][inputs.rules_distance]
    return f"{f['corrected_of_lt']} x the lactate threshold speed ({hms(corrected)})"


def accepted_speed(inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any]) -> Optional[float]:
    """The fastest race pace (m/s) feasibility accepts. With a goal: the fastest goal that fails neither
    goal_vs_threshold nor goal_vs_prediction; without one: the corrected goal's pace. None when unknown."""
    dist = float(inputs.race_m)
    if not inputs.goal_time_s:
        corrected = realistic_goal_s(inputs, snap, rules)
        return dist / corrected if corrected else None
    f = rules["feasibility"]
    limits = []
    if snap.lt_speed_mps is not None:
        limits.append(float(f[inputs.rules_distance]["max_goal_of_lt"]) * snap.lt_speed_mps)
    pred = race_prediction(inputs, snap)
    if pred:
        limits.append(dist / (pred * (1 - float(f["ambitious_pct"]) / 100.0)))
    return min(limits) if limits else None


def plans_mp(rules: Mapping[str, Any], inputs: PlanInputs) -> bool:
    """Whether the race distance's quality mix plans marathon-pace sessions (mp, mp_short): the marathon and the
    half do, a 5K and a 10K do not (their mp band is the race's own step)."""
    mix = by_distance(rules, inputs.rules_distance, "quality_mix")
    return any(str(k).split("_")[0] == "mp" for phase in mix.values() for group in phase for k in group)


def goal_out_of_reach(inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any]) -> bool:
    """A goal feasibility fails (a fail-level goal check): faster than max_goal_of_lt x the LT speed
    (goal_vs_threshold) or more than unrealistic_pct faster than Garmin's prediction (goal_unrealistic), with
    feasibility's own rounding. False without a goal."""
    goal = inputs.goal_time_s
    if not goal:
        return False
    f = rules["feasibility"]
    lt = snap.lt_speed_mps
    limit = float(f[inputs.rules_distance]["max_goal_of_lt"])
    if lt is not None and round((float(inputs.race_m) / goal) / lt, 3) > limit:
        return True
    pred = race_prediction(inputs, snap)
    if not pred:
        return False
    return round(100.0 * (pred - goal) / pred, 1) > float(f["unrealistic_pct"])


RACE_PACE_NAMES = (("half", "half-marathon"), ("10k", "10K"), ("5k", "5K"))


def race_pace_sessions(inputs: PlanInputs) -> str:
    """How the pace warnings name the sessions and steps at the race's pace (the "mp" band): "MP sessions" for a
    marathon, else the distance's race-pace steps ("5K race-pace steps"; 1.2.0 live test A6: a 5K's warnings
    spoke of MP sessions it does not have)."""
    if mp_label(inputs) == "mp":
        return "MP sessions"
    race = float(inputs.race_m)
    name = next(
        (label for d, label in RACE_PACE_NAMES if abs(race - float(DISTANCES[d])) <= 0.01 * float(DISTANCES[d])),
        f"{km(race)} km",
    )
    return f"{name} race-pace steps"


def marathon_pace(
    inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any], warnings: List[Dict[str, Any]]
) -> Optional[MetersPerSecond]:
    """The race pace of the MP sessions (the half's race pace for a half; a 5K's or 10K's race-pace steps). With
    a goal: the goal pace, clamped to mp_of_lt_sanity x LT, but never raised past what feasibility accepts (a
    warning when the goal itself is beyond it). Without one, or with a goal out of reach (goal_out_of_reach: it
    fails a goal check, 1.2.0 live test A6): the pace of feasibility's corrected goal (Garmin's prediction, or
    slower), never raised to the sanity band (a warning instead). Before, an out-of-reach goal was clamped to
    the band's top, a pace neither the goal nor the corrected goal (a fictional 5K in 0:17:00 against a
    corrected 0:21:00 raced at 110% of LT). None without an LT speed, or without a goal or a prediction."""
    dist = inputs.race_m
    lt = snap.lt_speed_mps
    goal = inputs.goal_time_s
    if lt is None or not (goal or race_prediction(inputs, snap)):
        return None
    out_of_reach = goal_out_of_reach(inputs, snap, rules)
    planned = None if out_of_reach else goal  # the goal the race pace follows
    accept = accepted_speed(inputs, snap, rules)
    accept_planned = accepted_speed(dataclasses.replace(inputs, goal_time_s=planned), snap, rules)
    corrected = corrected_goal_s(inputs, snap, rules)
    mp = dist / (planned or corrected or 1)
    # a goal out of reach races at the corrected goal feasibility answers; without a goal the warnings name
    # where the pace comes from (no corrected goal is answered then)
    what = (
        "goal pace"
        if planned
        else f"the corrected goal {hms(corrected or 0)}"
        if goal
        else corrected_source(inputs, snap, rules, corrected or 0)
    )
    sessions = race_pace_sessions(inputs)
    lo, hi = (float(x) for x in by_distance(rules, inputs.rules_distance, "mp_of_lt_sanity"))
    ratio = mp / lt
    if ratio > hi:
        mp = lt * hi
    elif ratio < lo and plans_mp(rules, inputs):  # v4: a 5K's or 10K's race pace is never made faster than the goal
        target = lt * lo if accept_planned is None else min(lt * lo, accept_planned)
        if target > mp:
            mp = target
    if mp != dist / (planned or corrected or 1):
        warnings.append(
            {
                "id": "mp_clamped",
                "dates": [],
                "detail": f"{what} at {round(ratio * 100)}% of threshold speed; {sessions} use {round(mp / lt * 100)}%",
            }
        )
    if mp / lt < lo - 1e-9:
        warnings.append(
            {
                "id": "mp_below_band",
                "dates": [],
                "detail": f"{sessions} at {pace_text(mp)}/km, {round(mp / lt * 100)}% of threshold "
                f"speed: below {round(lo * 100)}%, but no faster than feasibility accepts "
                f"({what})",
            }
        )
    if goal and accept is not None and dist / goal > accept + 1e-9:
        if out_of_reach and corrected:
            # 1.2.0 final review: one accepted pace, the corrected goal's (the threshold check's own pace, faster
            # than it when Garmin's prediction is slower, read as a second accepted pace in the same sentence)
            detail = (
                f"goal pace {pace_text(dist / goal)}/km is out of reach (a goal check fails): {sessions} use "
                f"the corrected goal {hms(corrected)} ({pace_text(mp)}/km)"
            )
        else:
            # owner's second live test: one pace, labelled (the check's limit pace stood beside the corrected
            # goal, Garmin's prediction rounded up, as "4:51/km feasibility accepts (corrected goal 0:50:00)":
            # two different numbers read as one)
            kept = (
                f"{sessions} keep the goal pace"
                if abs(mp - dist / goal) < 1e-9
                else f"{sessions} use {pace_text(mp)}/km"
            )
            detail = (
                f"goal pace {pace_text(dist / goal)}/km is faster than {pace_text(accept)}/km "
                f"({hms(int(round(dist / accept)))}), the fastest goal feasibility passes without calling it "
                f"ambitious; {kept}"
            )
        warnings.append({"id": "goal_beyond_feasible", "dates": [], "detail": detail})
    return MetersPerSecond(mp)


def context(inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any]) -> Context:
    check_inputs(inputs)
    rules = rules_for(rules, inputs)
    warnings: List[Dict[str, Any]] = []
    missing: List[str] = []
    weeks_m = list(snap.week_m)[-int(rules["km0_weeks"]) :]
    if not weeks_m or sum(weeks_m) <= 0:
        raise PlanError("no runs in the last weeks, so the plan has no starting volume")
    km0 = Meters(sum(weeks_m) / len(weeks_m))
    if len(weeks_m) < int(rules["km0_weeks"]):
        missing.append("history_weeks")
    if snap.lt_speed_mps is None:
        missing += ["lt_speed", "pace_targets", "long_run_time_cap"]
    mp = marathon_pace(inputs, snap, rules, warnings)
    if mp is None and snap.lt_speed_mps is not None:
        missing.append("marathon_pace")
    longest = snap.longest_run_8w_m or Meters(0.0)
    if snap.longest_run_8w_m is None:
        missing.append("longest_run_8w")
    fixed: Dict[dt.date, List[FixedSession]] = {}
    for f in snap.fixed:
        fixed.setdefault(f.date, []).append(f)
    realistic = realistic_goal_s(inputs, snap, rules)
    paces = Paces(
        snap.lt_speed_mps,
        mp,
        rules,
        anchored=anchored_bands(snap.lt_speed_mps, snap, rules, warnings),
        mp_estimate=float(inputs.race_m) / realistic if realistic else None,
    )
    paces.mp_label = mp_label(inputs)
    report_out_of_limits(paces, warnings, missing)
    long_wd = long_run_weekday(inputs)
    if long_wd != inputs.long_run_day:  # rule 6: a long-run day that is a rest day or not a run day
        warnings.append(
            {
                "id": "long_run_day_not_a_run_day",
                "dates": [],
                "detail": f"the long-run day ({WEEKDAYS[inputs.long_run_day]}) is not a run day: the long "
                f"runs go on the nearest run day ({WEEKDAYS[long_wd]})",
            }
        )
    return Context(inputs, snap, rules, paces, km0, longest, [], fixed, warnings, missing)


TEXT_ULTRA = "distance_km above 42.195 is an ultra: the plan rules cover running races from 3 km to the marathon"
TEXT_SWIM_INPUTS = (
    "swim_days, long_swim_day, swim_quality, max_long_swim_m, swim_threshold_s and pool_length_m "
    "are for a swim race (sport swim)"
)


TEXT_QUALITY_GIVEN = (
    "quality_given is for a plan of several sports (run, bike or swim, each a planned sport, once; "
    "bike with bike_quality)"
)


def report_out_of_limits(paces: Paces, warnings: List[Dict[str, Any]], missing: List[str]) -> None:
    """A band outside speed_limits_mps leaves its steps without a pace target: listed as missing
    (pace_targets.<band>) with a warning, never dropped silently (bands_match_roles checks it)."""
    names = [n for n in (*paces.rules["bands_of_lt"], "mp") if paces.out_of_limits(n)]
    new = [n for n in names if f"pace_targets.{n}" not in missing]
    if not new:
        return
    missing += [f"pace_targets.{n}" for n in new]
    lo, hi = paces.limits
    warnings.append(
        {
            "id": "band_out_of_limits",
            "dates": [],
            "detail": f"the {', '.join(new)} band{'s' if len(new) > 1 else ''} outside {lo}-{hi} m/s: "
            f"those steps carry no pace target",
        }
    )


def check_inputs(i: PlanInputs) -> None:
    if i.goal != "race":  # 1.2.2: a fitness plan (plan_fitness)
        _planner("fitness").check_inputs(i)
        return
    if multisport(i):
        _planner("multi").check_inputs(i)
        return
    if i.tri_preset is not None or i.legs_m is not None or i.brick_day is not None:
        raise PlanError("tri_preset, legs and brick_day are for a triathlon (sport tri)")
    if i.quality_given:
        raise PlanError(TEXT_QUALITY_GIVEN)
    if i.bike_days or i.long_ride_day is not None or i.bike_quality is not None or i.max_long_ride_min is not None:
        raise PlanError(
            "bike_days, long_ride_day, bike_quality and max_long_ride_min are for a plan that schedules "
            "rides (plan_sports bike)"
        )
    if i._swim_echo():
        raise PlanError(TEXT_SWIM_INPUTS)
    if i.race_distance not in RACE_DISTANCES:
        raise PlanError("race_distance must be 5k, 10k, half, marathon or custom")
    cd = RULES["custom_distance"]
    if i.race_distance == "custom":
        if i.distance_m is None or not math.isfinite(i.distance_m):
            raise PlanError("a custom race_distance needs distance_km")
        if i.distance_m > float(cd["max_km"]) * 1000.0 + 1e-6:
            raise PlanError(TEXT_ULTRA)
        if i.distance_m < float(cd["min_km"]) * 1000.0 - 1e-6:
            raise PlanError(f"distance_km must be from {cd['min_km']} to {cd['max_km']}")
    elif i.distance_m is not None:
        raise PlanError("distance_km is only for race_distance custom")
    if not set(i.run_days) <= set(range(7)) or not set(i.rest_days) <= set(range(7)):
        raise PlanError("run_days and rest_days are weekdays")
    if not set(i.run_days) - set(i.rest_days):
        raise PlanError("no run day is left once the rest days are taken out")
    if i.long_run_day not in range(7):
        raise PlanError("long_run_day must be a weekday")
    if not 0 <= i.quality_per_week <= 2:
        raise PlanError("quality_per_week must be 0, 1 or 2")
    long_min = float(RULES["max_long_km_min"][i.rules_distance])
    if not long_min <= i.max_long_km <= 32:
        raise PlanError(f"max_long_km must be from {long_min:g} to 32")
    if not 0.2 <= i.long_share <= 0.6:
        raise PlanError("long_share must be from 0.2 to 0.6")
    lo, hi = goal_bounds(i)
    if i.goal_time_s is not None and not lo <= i.goal_time_s <= hi:
        raise PlanError(f"goal_time must be from {hms(lo)} to {hms(hi)}")
    for b in i.b_races:
        if b.kind not in B_RACE_KINDS:
            raise PlanError(TEXT_B_RACE_KIND)
    for o in i.overrides:
        if o.kind not in OVERRIDE_KINDS:
            raise PlanError("unknown override kind")
    if not 0.0 <= i.easy_band_slowdown <= MAX_EASY_BAND_SLOWDOWN:
        raise PlanError("easy_band_slowdown must be from 0 to 0.1")
