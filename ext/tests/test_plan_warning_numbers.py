"""The warning-number checker (1.2.0 app test, round 5): every number a warning states about the plan -- the metres,
km, minutes and times of volume_capped, peak_capped, b_race_capped, long_ride_shortened and the goal and pace
warnings -- matches the plan's final sessions, weeks and inputs, after every pass that runs after the warning was
written (the load cap's cuts, the athlete's edits, a yard pool's whole-yard sets, display rounding). Before, the
warnings were written while the weeks were built and nothing compared them with the answer: a 25 yd plan said "no
swim is longer than 1600 m" beside 1554 m swims (G12).

problems(plan) reads a plan answer (plan_engine.plan_answer's dict, or a golden's "plan") and returns one line per
number that does not match; a text it does not know is skipped. The scratchpad fuzz harness calls it on every plan
it builds. Standard library only.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import glob
import json
import os
import re
import unittest
from typing import Any, Dict, List, Mapping, Optional

import plan_engine as pe
import plan_multi as pm

HERE = os.path.dirname(os.path.abspath(__file__))
D = dt.date
TODAY = D(2027, 11, 24)

_SWIM_CAPPED = re.compile(
    r"^week (\d+): no swim is longer than (\d+) m \(.*?\), so the week ends at (\d+) of (\d+) m "
    r"\((\d+) swims?\)(.*)$"
)
_BLOCKED_SHARE = re.compile(r"; the blocked date\(s\) [^;]* take their share \((\d+) m\)")
_NOT_PLACED = re.compile(r"; the other (\d+) m are not placed")
_CALENDAR_SHARE = re.compile(
    r"; the long swim on the calendar on [\d-]+ stands in for the week's long swim "
    r"\((\d+) m\)"
)
_CALENDAR_OTHER = re.compile(r"; the other swims on the calendar take (\d+) m")  # C1: they count toward the week
_THEN = re.compile(r"; then .*? left the week at ([\d.]+) of ([\d.]+) (m|km|min)\b")


def _sport(s: Mapping[str, Any]) -> str:
    return str(s.get("sport") or "run")


def _week(plan: Mapping[str, Any], number: int) -> Optional[Mapping[str, Any]]:
    return next((w for w in plan.get("weeks") or [] if w.get("week") == number), None)


def _swims(w: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    return [s for s in w.get("sessions") or [] if _sport(s) == "swim" and s.get("role") not in ("race", "b_race")]


def _swim_target(plan: Mapping[str, Any], w: Mapping[str, Any]) -> Optional[float]:
    block = (w.get("sports") or {}).get("swim")
    if block is not None:
        return float(block["target"]) if block.get("target") is not None else None
    if (plan.get("race") or {}).get("sport") == "swim":  # a swim plan's week: its own keys (plan_swim.week_json)
        return float(w["target_m"]) if w.get("target_m") is not None else None
    return None


def _sport_block(w: Mapping[str, Any], sport: str) -> Optional[Dict[str, float]]:
    """A week's {target, planned} of `sport` in its unit (km, min, m), from either week shape: a plan of several
    sports' sports.<sport> {unit, target, planned}, a bike plan's {target_min, planned_min}, the runs' target_km and
    planned_km."""
    if sport == "run":
        return {"target": float(w.get("target_km") or 0.0), "planned": float(w.get("planned_km") or 0.0)}
    block = (w.get("sports") or {}).get(sport)
    if block is None:
        return None
    t, p = block.get("target", block.get("target_min")), block.get("planned", block.get("planned_min"))
    return None if t is None or p is None else {"target": float(t), "planned": float(p)}


def _then_clause(plan: Mapping[str, Any], x: Mapping[str, Any]) -> List[str]:
    """A volume_capped of any sport that goes on with what a later pass left ("...; then the load cap's cut left
    the week at 3100 of 3800 m"): those are the week's final numbers (pe.volume_after_passes)."""
    then = _THEN.search(str(x.get("detail", "")))
    if then is None or not x.get("dates"):
        return []
    w = next((w for w in plan.get("weeks") or [] if w.get("start") == x["dates"][0]), None)
    sport = {"km": "run", "min": "bike", "m": "swim"}[then[3]]
    block = _sport_block(w, sport) if w is not None else None
    if block is None:
        return [f"volume_capped {x['dates'][0]}: no {sport} week to match '{then[0][2:]}'"]
    slack = 0.05 if sport == "run" else 1.0
    out = []
    for name, said in (("planned", float(then[1])), ("target", float(then[2]))):
        if abs(said - block[name]) > slack:
            out.append(
                f"volume_capped {x['dates'][0]}: '{then[0][2:]}', the week's {sport} {name} is "
                f"{block[name]:g} {then[3]}"
            )
    return out


def _swim_capped(plan: Mapping[str, Any], x: Mapping[str, Any]) -> List[str]:
    m = _SWIM_CAPPED.match(str(x.get("detail", "")))
    if not m:
        return []
    number, top, ends, of, count, rest = int(m[1]), int(m[2]), int(m[3]), int(m[4]), int(m[5]), m[6]
    w = _week(plan, number)
    if w is None:
        return [f"volume_capped: week {number} is not in the plan"]
    swims = _swims(w)
    metres = [float(s.get("m") or 0.0) for s in swims]
    out = []
    slack = len(swims) + 1.0  # each swim's metres are rounded on their own
    target = _swim_target(plan, w)
    if target is not None and abs(of - target) > 1.0:
        out.append(f"volume_capped week {number}: target {of} m, the week's target is {target:g} m")
    then = _THEN.search(rest)
    if then is not None:  # the week as built, then a later pass: the final numbers are the clause's
        if abs(float(then[1]) - sum(metres)) > slack:
            out.append(f"volume_capped week {number}: 'left the week at {then[1]}', its swims hold {sum(metres):g} m")
        if metres and max(metres) > top + 1.0:
            out.append(f"volume_capped week {number}: no swim longer than {top} m, a swim of {max(metres):g} m")
        return out
    if metres and abs(max(metres) - top) > 1.0:
        out.append(
            f"volume_capped week {number}: 'no swim is longer than {top} m', its longest swim is {max(metres):g} m"
        )
    if abs(ends - sum(metres)) > slack:
        out.append(f"volume_capped week {number}: 'ends at {ends} m', its swims hold {sum(metres):g} m")
    if count != len(swims):
        out.append(f"volume_capped week {number}: '{count} swims', the week holds {len(swims)}")
    other = _NOT_PLACED.search(rest)
    if other is not None:
        lost = _BLOCKED_SHARE.search(rest)
        cal = _CALENDAR_SHARE.search(rest)  # D-cal: the calendar's long swim stands in for its share of the week
        more = _CALENDAR_OTHER.search(rest)
        left = of - ends - (int(lost[1]) if lost else 0) - (int(cal[1]) if cal else 0) - (int(more[1]) if more else 0)
        if abs(int(other[1]) - left) > slack:
            out.append(
                f"volume_capped week {number}: 'the other {other[1]} m are not placed', "
                f"{of} - {ends}{' - ' + lost[1] if lost else ''}{' - ' + cal[1] if cal else ''} = {left} m"
            )
    return out


_PEAK_LARGER = re.compile(
    r"^weekly (km|ride time) held at ([\d.]+) (km|min), the larger of ([\d.]+) x the biggest "
    r"week of the last \d+ \(([\d.]+) (?:km|min)\) and the start ([\d.]+) (?:km|min) \+ "
    r"([\d.]+) (?:km|min);"
)
_PEAK_SWIM = re.compile(r"^weekly swim volume held at (\d+) m: (.*); deloads still apply$")
_SWIM_RACE_CAP = re.compile(
    r"^([\d.]+) x the (\d+) m (?:race|swim leg|a supporting swim plans for); .* would be (\d+) m$"
)
_SWIM_UNDER = re.compile(r"^the larger of .*, under ([\d.]+) x the (\d+) m .*\((\d+) m\)$")


def _targets(plan: Mapping[str, Any], sport: str) -> List[float]:
    out = []
    for w in plan.get("weeks") or []:
        if w.get("kind") == "week0":
            continue
        block = _sport_block(w, sport)
        if block is not None:
            out.append(block["target"])
    return out


def _peak_capped(plan: Mapping[str, Any], x: Mapping[str, Any]) -> List[str]:
    """peak_capped: the ceiling it names is what the weeks grow to (no week's target above it) and follows from the
    numbers beside it: the larger of the two terms (runs and rides, within their display rounding), or a swim's
    race cap (of_race x the swims' race distance, the 100 m step) when the text names it as what holds."""
    text = str(x.get("detail", ""))
    out: List[str] = []
    m = _PEAK_LARGER.match(text)
    if m is not None:
        sport, unit = ("run", "km") if m[1] == "km" else ("bike", "min")
        ceiling, factor, biggest, start, over = (float(m[i]) for i in (2, 4, 5, 6, 7))
        want = max(factor * biggest, start + over)
        slack = (0.05 * factor + 0.1) if unit == "km" else (0.5 * factor + 1.0)
        if abs(ceiling - want) > slack:
            out.append(
                f"peak_capped: held at {ceiling:g} {unit}, the larger of {factor:g} x {biggest:g} and "
                f"{start:g} + {over:g} is {want:g} {unit}"
            )
        top = max(_targets(plan, sport), default=0.0)
        if top > ceiling + (0.05 if unit == "km" else 1.0):
            out.append(f"peak_capped: held at {ceiling:g} {unit}, a week's {sport} target is {top:g} {unit}")
        return out
    m = _PEAK_SWIM.match(text)
    if m is None:
        return out
    ceiling = float(m[1])
    top = max(_targets(plan, "swim"), default=0.0)
    if top > ceiling + 1.0:
        out.append(f"peak_capped: swims held at {ceiling:g} m, a week's swim target is {top:g} m")
    cap = _SWIM_RACE_CAP.match(m[2])
    if cap is not None:
        want = (float(cap[1]) * float(cap[2])) // 100 * 100
        if abs(ceiling - want) > 1.0:
            out.append(f"peak_capped: swims held at {ceiling:g} m by {cap[1]} x {cap[2]} m = {want:g} m")
        if float(cap[3]) <= ceiling:
            out.append(f"peak_capped: the larger term ({cap[3]} m) would not be held by {ceiling:g} m")
    under = _SWIM_UNDER.match(m[2])
    if under is not None and (
        ceiling > float(under[3]) + 1.0 or abs(float(under[1]) * float(under[2]) - float(under[3])) > 1.0
    ):
        out.append(f"peak_capped: swims held at {ceiling:g} m, 'under {under[1]} x {under[2]} m ({under[3]} m)'")
    return out


_B_RUNS_AT_MOST = re.compile(
    r"^runs on the \d+ mini-taper days of the [\w .-]+ B race on [\d-]+ \([\d-]+ to "
    r"[\d-]+\) are held to at most ([\d.]+) km"
)
_B_THEN = re.compile(r"; then .* left (?:it at ([\d.]+) (?:km|min)|no (?:long )?(?:run|ride) that day)$")
_B_LONG_HELD = re.compile(r"^the long (run|ride) is (?:held at|an easy run of) ([\d.]+) (km|min)\b")


def _on(plan: Mapping[str, Any], day: str, sport: str) -> List[Mapping[str, Any]]:
    return [
        s
        for w in plan.get("weeks") or []
        for s in w.get("sessions") or []
        if s.get("date") == day
        and _sport(s) == sport
        and s.get("role") not in ("race", "b_race")
        and not str(s.get("key", "")).endswith("-brick")
    ]


def _b_race_capped(plan: Mapping[str, Any], x: Mapping[str, Any]) -> List[str]:
    """b_race_capped: the race-week runs it dates are at most its km; the long run or ride it holds is that long."""
    text = str(x.get("detail", ""))
    out: List[str] = []
    m = _B_RUNS_AT_MOST.match(text)
    if m is not None:
        for day in x.get("dates") or []:
            for s in _on(plan, day, "run"):
                if float(s.get("km") or 0.0) > float(m[1]) + 1e-9:
                    out.append(f"b_race_capped {day}: a run of {s.get('km')} km, 'at most {m[1]} km'")
        return out
    m = _B_LONG_HELD.match(text)
    if m is not None:
        sport, field = ("run", "km") if m[1] == "run" else ("bike", "minutes")
        then = _B_THEN.search(text)  # the day's final long session after the week's later passes
        for day in x.get("dates") or []:
            role = "long" if " is held at " in text else "easy"  # "is an easy run of": the day's easy run
            longs = [float(s.get(field) or 0.0) for s in _on(plan, day, sport) if s.get("role") == role]
            got = [float(s.get(field) or 0.0) for s in _on(plan, day, sport)]
            if then is not None and then[1] is None:
                if longs:
                    out.append(f"b_race_capped {day}: 'no long {m[1]} that day', that day holds {longs}")
            elif then is not None:
                if float(then[1]) not in longs:
                    out.append(f"b_race_capped {day}: the long {m[1]} 'left at {then[1]}', that day holds {longs}")
            elif got and float(m[2]) not in got:
                out.append(f"b_race_capped {day}: the long {m[1]} 'held at {m[2]} {m[3]}', that day holds {got}")
    elif text.startswith("no long ride: "):
        for day in x.get("dates") or []:
            if any(s.get("role") == "long" for s in _on(plan, day, "bike")):
                out.append(f"b_race_capped {day}: 'no long ride', that day has one")
    return out


def race_sessions(plan: Mapping[str, Any]) -> List[str]:
    """Every B race session has km null and the minutes the load model counts (acwr.b_races), and a sport
    other than run when it has one (a run B race has none, as every run session); a triathlon's race the
    event's minutes (app test 8a)."""
    out = []
    loads = {x["date"]: x["minutes"] for x in (plan.get("acwr") or {}).get("b_races") or []}
    event = (plan.get("race") or {}).get("event_minutes")
    for w in plan.get("weeks") or []:
        for s in w.get("sessions") or []:
            if s.get("role") == "b_race" and not w.get("history"):
                if s.get("sport") == "run" or s.get("km") is not None or s.get("minutes") is None:
                    out.append(
                        f"b_race {s.get('date')}: sport {s.get('sport')}, km {s.get('km')}, minutes {s.get('minutes')}"
                    )
                elif s["date"] in loads and loads[s["date"]] != s["minutes"]:
                    out.append(f"b_race {s['date']}: {s['minutes']} min, the load model counts {loads[s['date']]}")
            if s.get("role") == "race" and s.get("sport") == "tri" and event and s.get("minutes") != event:
                out.append(f"race {s.get('date')}: {s.get('minutes')} min, the event is {event} min")
    return out


def week_totals(plan: Mapping[str, Any]) -> List[str]:
    """Each week's planned_km is the sum of its runs' km as shown (brick runs apart), and a swim week's planned
    metres the sum of its swims' metres (app test 6d: a week 0.1 km over the sum of its runs as shown)."""
    out = []
    for w in plan.get("weeks") or []:
        runs = [
            s
            for s in w.get("sessions") or []
            if _sport(s) == "run"
            and s.get("role") not in ("race", "b_race")
            and not str(s.get("key", "")).endswith("-brick")
        ]
        if runs and w.get("planned_km") is not None:
            shown = round(sum(float(s.get("km") or 0.0) for s in runs), 1)
            if abs(shown - float(w["planned_km"])) > 0.01:
                out.append(f"week {w.get('week')}: planned_km {w['planned_km']}, its runs show {shown} km")
        bricks = [s for s in w.get("sessions") or [] if str(s.get("key", "")).endswith("-brick")]
        if bricks or "brick_km" in w:  # app test 8e: the brick runs' km beside planned_km
            shown_b = round(sum(float(s.get("km") or 0.0) for s in bricks), 1)
            if not bricks or w.get("brick_km") is None or abs(shown_b - float(w["brick_km"])) > 0.01:
                out.append(f"week {w.get('week')}: brick_km {w.get('brick_km')}, its brick runs show {shown_b} km")
        block = (w.get("sports") or {}).get("swim")
        swims = _swims(w)
        if block is not None and block.get("planned") is not None and swims:
            shown_m = sum(int(s.get("m") or 0) for s in swims)
            if shown_m != int(block["planned"]):
                out.append(f"week {w.get('week')}: swims planned {block['planned']} m, its swims show {shown_m} m")
    return out


_LONG_RIDE_UNDER = re.compile(r"plan the long ride under your longest ride of the last \d+ weeks \((\d+) min\)")
_LONG_RIDE_SHARE = re.compile(r"the long ride then takes its share of the week \((\d+)(?:-(\d+))? min\)")
_PREDICTION = re.compile(r"Garmin's prediction (\d+):(\d\d):(\d\d)(, rounded up to (\d+):(\d\d):(\d\d))?")


def _long_ride_shortened(plan: Mapping[str, Any], x: Mapping[str, Any]) -> List[str]:
    """long_ride_shortened: the long rides of the weeks it dates are under the longest recent ride it names, and
    "takes its share of the week (N min)" / "(N-M min)" are their shortest and longest."""
    text = str(x.get("detail", ""))
    starts = set(x.get("dates") or [])
    longs = [
        float(s.get("minutes") or 0.0)
        for w in plan.get("weeks") or []
        if w.get("start") in starts
        for s in w.get("sessions") or []
        if _sport(s) == "bike" and s.get("role") == "long"
    ]
    out: List[str] = []
    under = _LONG_RIDE_UNDER.search(text)
    if under is not None and longs and max(longs) >= float(under[1]):
        out.append(
            f"long_ride_shortened: a long ride of {max(longs):g} min, 'under your longest ride ({under[1]} min)'"
        )
    share = _LONG_RIDE_SHARE.search(text)
    if share is not None and longs:
        lo, hi = float(share[1]), float(share[2] or share[1])
        if (lo, hi) != (min(longs), max(longs)):
            out.append(
                f"long_ride_shortened: 'its share of the week ({share[0].split('(')[-1]}', the long rides are "
                f"{min(longs):g}-{max(longs):g} min"
            )
    return out


def _prediction(plan: Mapping[str, Any], x: Mapping[str, Any]) -> List[str]:
    """ "Garmin's prediction H:MM:SS" is Garmin's own time; the paces use the whole minute up, said beside it when it
    differs ("..., rounded up to H:MM:00"), so a prediction off the whole minute never stands alone."""
    out = []
    for m in _PREDICTION.finditer(str(x.get("detail", ""))):
        pred = int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
        if m[4] is None:
            if pred % 60:
                out.append(f"{x.get('id')}: Garmin's prediction {m[1]}:{m[2]}:{m[3]} with no whole minute beside it")
            continue
        up = int(m[5]) * 3600 + int(m[6]) * 60 + int(m[7])
        if up != -(-pred // 60) * 60 or up == pred:
            out.append(f"{x.get('id')}: '{m[0]}' is not the whole minute up")
    return out


_CORRECTED = re.compile(r"uses? the corrected goal (\d+):(\d\d):(\d\d) \((\d+):(\d\d)/(km|100 m)\)")


def _race_m(race: Mapping[str, Any]) -> float:
    if race.get("distance_m"):
        return float(race["distance_m"])
    if race.get("distance_km"):
        return 1000.0 * float(race["distance_km"])
    return float(pe.DISTANCES.get(str(race.get("distance")), 0.0))


def _corrected_goal(plan: Mapping[str, Any], x: Mapping[str, Any]) -> List[str]:
    """goal_beyond_feasible for a goal out of reach: "use the corrected goal H:MM:SS (P/km)" names feasibility's
    corrected goal and its pace over the race distance, and the race block's race pace is that pace unless the
    sanity band clamped it (mp_clamped) (app test 8c and 8g)."""
    m = _CORRECTED.search(str(x.get("detail", "")))
    if m is None:
        return []
    out = []
    goal = int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
    said = f"{m[1]}:{m[2]}:{m[3]}"
    feas = plan.get("feasibility") or {}
    if feas.get("corrected_goal_s") is not None and int(feas["corrected_goal_s"]) != goal:
        out.append(f"goal_beyond_feasible: corrected goal {said}, feasibility says {feas.get('corrected_goal')}")
    race = plan.get("race") or {}
    dist = _race_m(race)
    if dist <= 0:
        return out
    per = 1000.0 if m[6] == "km" else 100.0
    pace = f"{m[4]}:{m[5]}"
    if abs(int(m[4]) * 60 + int(m[5]) - goal / dist * per) > 1.0:
        out.append(f"goal_beyond_feasible: {pace}/{m[6]} is not the pace of {said}")
    shown = race.get("race_pace_100m") if m[6] == "100 m" else race.get("race_pace") or race.get("marathon_pace")
    clamped = any(w.get("id") == "mp_clamped" for w in plan.get("warnings") or [])
    if shown and shown != pace and not clamped:
        out.append(f"goal_beyond_feasible: {pace}/{m[6]}, the race block says {shown}")
    return out


CHECKS = {
    "volume_capped": (_swim_capped, _then_clause),
    "peak_capped": (_peak_capped,),
    "b_race_capped": (_b_race_capped,),
    "long_ride_shortened": (_long_ride_shortened,),
    "mp_below_band": (_prediction,),
    "mp_clamped": (_prediction,),
    "goal_beyond_feasible": (_prediction, _corrected_goal),
}


def problems(plan: Mapping[str, Any]) -> List[str]:
    """Every number of a known warning text that does not match the plan answer (empty: all match)."""
    out: List[str] = week_totals(plan) + race_sessions(plan)
    for x in plan.get("warnings") or []:
        for check in CHECKS.get(str(x.get("id")), ()):
            out += check(plan, x)
    return out


# --- fictional plans the checker runs on (the goldens are read from fixtures/plan) ---------------------------------


def _swim_history(week_m: float) -> List[float]:
    return [week_m] * 8


def fictional_plans() -> List[Dict[str, Any]]:
    """Plans whose warnings carry the numbers the checker reads: a 25 yd swim plan with two swim days (the long-swim
    cap in whole yard sets), a 25 m one, a 10K with swims, and a half with swims and the load cap."""
    run_km = [30, 32, 30, 34, 31, 33, 32, 34]
    bike_h = [3, 3.5, 3, 4, 3.5, 4, 3.5, 4]
    yd = pm.sample_snapshot(TODAY, run_km, bike_h, _swim_history(5200.0))
    ramp_of = (0.5, 0.5, 0.6, 0.7, 0.8, 0.9, 1.1, 1.4)
    ramp = pm.sample_snapshot(TODAY, [15 * f for f in ramp_of], [3] * 8, [4000 * f for f in ramp_of], garmin_gap=0.0)
    cases = [
        pe.PlanInputs(
            race_date=D(2028, 4, 16),
            sport="swim",
            race_distance="custom",
            distance_m=3800.0,
            pool_length_m=22.86,
            swim_days=(1, 5),
            long_swim_day=5,
        ),
        pe.PlanInputs(
            race_date=D(2028, 4, 16),
            sport="swim",
            race_distance="custom",
            distance_m=3800.0,
            pool_length_m=25.0,
            swim_days=(1, 5),
            long_swim_day=5,
        ),
        pe.PlanInputs(
            race_date=D(2028, 3, 5),
            race_distance="10k",
            plan_sports=("run", "swim"),
            run_days=(1, 3, 5, 6),
            rest_days=(0, 2, 4),
            long_run_day=6,
        ),
    ]
    out = [pe.plan_answer(pe.build_plan(i, yd, what_if_runs=False)) for i in cases]
    out.append(pe.plan_answer(pe.build_plan(RAMP_HALF_SWIMS, ramp, what_if_runs=False)))
    return out


# a half with swims whose recent weeks ramp up: the combined load cap cuts week 3's swims after the swim planner
# said that week's volume_capped (app test 6b). (A 10K's ramp did until the combined cap could cut a strides
# run's easy body, owner's Claude-app test 4: it then cut the runs and left the swims.)
# (max_long_swim_m 1600: since L2 a supporting swim's long-swim cap comes from the longest recent swim, and the
# 1600 m cap of the 1500 m "race" before it is what held this week's swims)
RAMP_HALF_SWIMS = pe.PlanInputs(
    race_date=D(2028, 3, 5),
    race_distance="half",
    plan_sports=("run", "swim"),
    run_days=(1, 3, 5, 6),
    rest_days=(0, 2, 4),
    long_run_day=6,
    max_long_swim_m=1600.0,
)
RAMP_10K_SWIMS = dataclasses.replace(RAMP_HALF_SWIMS, race_distance="10k")
# a half with a run B race: its mini-taper caps race-week runs at 8 km (rule 7)
B_RACE_HALF = pe.PlanInputs(race_date=D(2028, 4, 30), race_distance="half", b_races=(pe.BRace(D(2028, 3, 26), "run"),))
GRAN_FONDO = pe.PlanInputs(
    race_date=D(2028, 5, 7),
    sport="bike",
    race_distance="custom",
    distance_m=120000.0,
    bike_days=(1, 3, 5),
    long_ride_day=5,
)


class WarningNumbers(unittest.TestCase):
    def test_golden_plans_say_their_own_numbers(self):
        paths = sorted(glob.glob(os.path.join(HERE, "fixtures", "plan", "g*.json")))
        self.assertGreaterEqual(len(paths), 16)
        for path in paths:
            with open(path, encoding="ascii") as fh:
                plan = json.load(fh)["plan"]
            with self.subTest(golden=os.path.basename(path)):
                self.assertEqual(problems(plan), [])

    def test_fictional_plans_say_their_own_numbers(self):
        for plan in fictional_plans():
            with self.subTest(race=plan["race"]):
                self.assertEqual(problems(plan), [])

    def test_a_yard_pool_says_the_metres_its_swims_hold(self):
        # app test 6a: a 1600 m long-swim cap in whole yard sets swims 1554 m (1700 yd); G12 said 1600 m and "the
        # other 200 m are not placed" where 5000 - 4663 = 337 m are not
        plan = fictional_plans()[0]
        said = [x for x in plan["warnings"] if x["id"] == "volume_capped" and "no swim is longer" in x["detail"]]
        self.assertTrue(said)
        for x in said:
            m = _SWIM_CAPPED.match(x["detail"])
            self.assertIsNotNone(m, x["detail"])
            w = _week(plan, int(m[1]))
            self.assertEqual(int(m[2]), max(int(s["m"]) for s in _swims(w)), x["detail"])

    def test_a_load_cap_cut_after_volume_capped_is_said_with_the_final_metres(self):
        # app test 6b: the swim planner said "the week ends at 4800 of 5100 m", then the combined load cap cut
        # the swims to 4600 m and the text stayed
        plan = fictional_plans()[-1]
        week3 = next(w for w in plan["weeks"] if w["week"] == 3)
        said = [
            x
            for x in plan["warnings"]
            if x["id"] == "volume_capped" and x["dates"] == [week3["start"]] and "no swim is longer" in x["detail"]
        ]
        self.assertEqual(len(said), 1)
        self.assertIn(
            "; then the load cap's cut (acwr_cut) left the week at "
            f"{week3['sports']['swim']['planned']} of {week3['sports']['swim']['target']} m",
            said[0]["detail"],
        )
        self.assertEqual(problems(plan), [])

    def test_a_week_an_edit_emptied_says_so_with_its_final_minutes(self):
        # app test 6g: a gran fondo week whose rides were all rested kept "easy rides stop at 90 min, so the week
        # ends below its target"
        snap = pm.sample_snapshot(TODAY, [20] * 8, [6] * 8, [2000] * 8)
        base = pe.build_plan(GRAN_FONDO, snap, what_if_runs=False)
        said = next(x for x in base["warnings"] if x["id"] == "volume_capped")
        week = next(w for w in base["weeks"] if w["start"] == said["dates"][0])
        rests = tuple(pe.Override("rest", date=D.fromisoformat(s["date"])) for s in week["sessions"])
        edited = pe.plan_answer(
            pe.build_plan(dataclasses.replace(GRAN_FONDO, overrides=rests), snap, what_if_runs=False)
        )
        self.assertEqual(len(edited["overrides"]["applied"]), len(rests))
        now = [x for x in edited["warnings"] if x["id"] == "volume_capped" and x["dates"] == said["dates"]]
        self.assertTrue(now)
        target = next(w for w in edited["weeks"] if w["start"] == said["dates"][0])["sports"]["bike"]["target_min"]
        for x in now:
            self.assertIn("your edits (overrides.applied)", x["detail"])
            self.assertTrue(x["detail"].endswith(f"left the week at 0 of {target} min"), x["detail"])
        self.assertEqual(problems(edited), [])

    def test_a_supporting_swim_names_the_race_cap_that_holds_it(self):
        # app test 6c: "held at 6000 m: the larger of 1.3 x the biggest week of the last 8 (5000 m) and the start +
        # 6000 m, at most 4.0 x the race distance" -- the larger term far above 6000 m, "the race distance" read
        # as the 10K
        snap = pm.sample_snapshot(TODAY, [30] * 8, [3] * 8, [5000] * 8)
        plan = pe.plan_answer(pe.build_plan(RAMP_10K_SWIMS, snap, what_if_runs=False))
        said = [x["detail"] for x in plan["warnings"] if x["id"] == "peak_capped" and "swim" in x["detail"]]
        self.assertEqual(
            said,
            [
                "weekly swim volume held at 6000 m: 4.0 x the 1500 m a supporting swim plans for; the "
                "larger of 1.3 x the biggest week of the last 8 (5000 m) and the start + 6000 m would "
                "be 11000 m; deloads still apply"
            ],
        )
        self.assertEqual(problems(plan), [])

    def test_b_race_week_runs_are_at_most_the_cap_and_the_week_sums_its_runs(self):
        # app test 6d: "race-week runs before a B race are held at 8.0 km" beside strides runs just under it, and
        # a planned_km over the runs' km as shown (the metres were summed before rounding)
        snap = pm.sample_snapshot(TODAY, [55, 60, 58, 62, 60, 64, 62, 66], [3] * 8, [3000] * 8)
        plan = pe.plan_answer(pe.build_plan(B_RACE_HALF, snap, what_if_runs=False))
        said = [x for x in plan["warnings"] if x["id"] == "b_race_capped" and x["detail"].startswith("runs on")]
        self.assertTrue(said)
        for x in said:
            self.assertRegex(
                x["detail"],
                r"^runs on the 4 mini-taper days of the run B race on [\d-]+ \([\d-]+ "
                r"to [\d-]+\) are held to at most 8\.0 km; the km are not made up$",
            )
            self.assertIsNotNone(_B_RUNS_AT_MOST.match(x["detail"]))
        self.assertEqual(problems(plan), [])
        self.assertEqual(week_totals(plan), [])

    def test_a_prediction_off_the_whole_minute_is_said_as_garmin_gives_it(self):
        # app test 6f: "Garmin's prediction 4:21:00" where Garmin said 4:20:20 (the paces' whole minute up)
        snap = dataclasses.replace(
            pm.sample_snapshot(TODAY, [50, 55, 52, 58, 55, 60, 58, 62], [3] * 8, [3000] * 8),
            prediction_s=(("marathon", 15620),),
        )
        plan = pe.plan_answer(
            pe.build_plan(pe.PlanInputs(race_date=D(2028, 5, 7), race_distance="marathon"), snap, what_if_runs=False)
        )
        said = [x["detail"] for x in plan["warnings"] if "Garmin's prediction" in x["detail"]]
        self.assertTrue(said)
        for t in said:
            self.assertIn("Garmin's prediction 4:20:20, rounded up to 4:21:00", t)
        self.assertEqual(problems(plan), [])

    def test_an_out_of_reach_goal_says_the_corrected_goal_and_its_pace(self):
        # app test 8c and 8g: the race pace and the warning's corrected goal and pace agree (a fictional 5K goal
        # far beyond its prediction, and a 1.5 km swim goal beyond its threshold)
        from test_plan_engine import _snap

        snap = _snap(TODAY, (40, 42, 38, 44, 41, 43, 40, 44), 14.0, lt=4.2, predictions=(("5k", 20 * 60 + 15),))
        run = pe.plan_answer(
            pe.build_plan(
                pe.PlanInputs(race_date=D(2028, 2, 13), race_distance="5k", goal_time_s=17 * 60),
                snap,
                what_if_runs=False,
            )
        )
        from test_plan_swim import G12_WEEKS, swim_inputs, swim_snapshot

        swim = pe.plan_answer(
            pe.build_plan(
                swim_inputs(
                    D(2028, 2, 6),
                    1500.0,
                    swim_days=(0, 2, 4, 6),
                    rest_days=(1, 5),
                    run_days=(0, 2, 3, 4, 6),
                    swim_quality=1,
                    pool_length_m=25.0,
                    goal_time_s=18 * 60,
                ),
                swim_snapshot(TODAY, G12_WEEKS, pool_m=25.0, pace_s=128.0, gap=None),
                what_if_runs=False,
            )
        )
        for plan in (run, swim):
            said = [x for x in plan["warnings"] if x["id"] == "goal_beyond_feasible"]
            self.assertTrue(said)
            self.assertTrue(_CORRECTED.search(said[0]["detail"]), said[0]["detail"])
            self.assertEqual(problems(plan), [])
        stale = dict(run, warnings=[dict(x, detail=x["detail"].replace("0:20:00", "0:21:00")) for x in run["warnings"]])
        self.assertTrue(any("feasibility says" in p for p in problems(stale)))

    def test_the_checker_catches_a_stale_number(self):
        plan = fictional_plans()[0]
        x = next(x for x in plan["warnings"] if x["id"] == "volume_capped" and "no swim is longer" in x["detail"])
        m = _SWIM_CAPPED.match(x["detail"])
        stale = dict(
            plan,
            warnings=[dict(x, detail=x["detail"].replace(f"longer than {m[2]} m", f"longer than {int(m[2]) + 80} m"))],
        )
        self.assertTrue(problems(stale))


if __name__ == "__main__":
    unittest.main()
