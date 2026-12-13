"""The swim planner's sessions: the steps of each kind of swim, build_session and race_session."""

from __future__ import annotations

import datetime as dt
import math
from typing import Any, List, Mapping, Optional, Sequence, Tuple

import plan_engine as pe

from plan_swim.rules import QUALITY_SWIMS, SPEC, SPORT, SWIM_RULES, swim_rules
from plan_swim.pool import SwimSetup, setup_of_ctx, speed


# --- sessions ---------------------------------------------------------------------------------------------------


def _pick(table: Sequence[Sequence[float]], size: float) -> float:
    return float(next(v for at, v in table if size >= float(at)))


def _units(meters: float, setup: SwimSetup, step: float = 100.0) -> float:
    """Metres -> whole pool units, rounded down to `step`."""
    return math.floor(meters / setup.unit_m / step + 1e-9) * step


def _m(units: float, setup: SwimSetup) -> float:
    return round(units * setup.unit_m, 2)


def _st(kind: str, units: float, setup: SwimSetup, band_name: Optional[str]) -> pe.Step:
    return pe.Step(kind, "distance", _m(units, setup), band_name)


def _rest(seconds: float) -> pe.Step:
    return pe.Step("rest", "time", float(seconds), None)


def _wrap(size_u: float, main_u: float) -> Tuple[float, float, float]:
    """(warm-up, cool-down, what is left of size_u for the main set and its easy part), in pool units."""
    sr = SWIM_RULES
    wu, cd = _pick(sr["warmup_u"], size_u), _pick(sr["cooldown_u"], size_u)
    return wu, cd, size_u - wu - cd - main_u


def easy_steps(
    size_u: float, setup: SwimSetup, rules: Mapping[str, Any], small: bool = False
) -> Optional[Tuple[pe.Step, ...]]:
    """Warm-up, 4-8 x 200 with short rests, cool-down; what the reps leave goes to the warm-up (up to 300). x 400
    only in a big session: when 8 x 200 and the warm-up's 300 cannot hold its main set and it holds at least 5 x
    400, more than 8 x 200 (1.2.0 app test: a 2300 m easy swim was 4 x 400, the metres of 8 x 200, from 100 more
    than 8 x 200). small (a race week's opener): x 100 when 4 x 200 does not fit. None when the session is too
    small for 4 reps."""
    e = swim_rules(rules)["easy"]
    wu, cd, main = _wrap(size_u, 0.0)
    lo, hi = (int(x) for x in e["reps"])
    rep, big = float(e["rep_u"]), float(e["big_rep_u"])
    if main > hi * rep + 300 and int(main // big) * big > hi * rep:
        rep = big
    if small and int(main // rep) < lo:
        rep = float(e.get("small_rep_u", rep))
    n = min(hi, int(main // rep))
    if n < lo:
        return None
    left = main - n * rep
    wu += left if left <= 300 else 0.0
    steps = [
        _st("warmup", wu, setup, "easy"),
        pe.Step("repeat", times=n, children=(_st("interval", rep, setup, "easy"), _rest(float(e["rest_s"])))),
    ]
    if left > 300:  # what 8 reps cannot hold: one continuous easy swim after them
        steps.append(_st("interval", left, setup, "easy"))
    return tuple(steps) + (_st("cooldown", cd, setup, "easy"),)


def long_steps(size_u: float, setup: SwimSetup) -> Optional[Tuple[pe.Step, ...]]:
    """Warm-up, one continuous swim at the long swim's effort, cool-down: every swim has a warm-up and a
    cool-down (the docs' swim library; 1.2.0 app test: long swims were one continuous swim). The session is
    `size_u` as before; the warm-up and cool-down are the easy swims' (_wrap), the rest is the continuous swim.
    None for no metres."""
    if size_u <= 0:
        return None
    wu, cd, main = _wrap(size_u, 0.0)
    if main <= 0:  # pragma: no cover - a swim is at least 1200 m, its warm-up and cool-down at most 600
        return (_st("interval", size_u, setup, "long"),)
    return (_st("warmup", wu, setup, "easy"), _st("interval", main, setup, "long"), _st("cooldown", cd, setup, "easy"))


def technique_steps(size_u: float, setup: SwimSetup, rules: Mapping[str, Any]) -> Optional[Tuple[pe.Step, ...]]:
    """Warm-up, 4-8 x 50 drills, 4-10 x 100 easy, short rests, cool-down; the rest to the warm-up."""
    t = swim_rules(rules)["technique"]
    wu, cd, main = _wrap(size_u, 0.0)
    d_lo, d_hi = (int(x) for x in t["drill_reps"])
    r_lo, r_hi = (int(x) for x in t["reps"])
    drill_u, rep_u = float(t["drill_u"]), float(t["rep_u"])
    drills = max(d_lo, min(d_hi, int(main * float(t["drill_share"]) // drill_u)))
    reps = min(r_hi, int((main - drills * drill_u) // rep_u))
    if reps < r_lo:
        return None
    left = main - drills * drill_u - reps * rep_u
    wu += left if left <= 300 else 0.0
    rest = float(t["rest_s"])
    steps = [
        _st("warmup", wu, setup, "easy"),
        pe.Step("repeat", times=drills, children=(_st("interval", drill_u, setup, "drill"), _rest(rest))),
        pe.Step("repeat", times=reps, children=(_st("interval", rep_u, setup, "easy"), _rest(rest))),
    ]
    if left > 300:  # what the sets cannot hold: one continuous easy swim after them
        steps.append(_st("interval", left, setup, "easy"))
    return tuple(steps) + (_st("cooldown", cd, setup, "easy"),)


def quality_steps(
    role: str, size_u: float, cap_u: float, setup: SwimSetup, rules: Mapping[str, Any], short: bool = False
) -> Optional[Tuple[pe.Step, ...]]:
    """Warm-up, an easy part (what the set leaves of the session), the set, cool-down. threshold: 8-15 x 100 at
    threshold pace, 15 s rest (10 s from 11 reps), down to min_reps (6) x 100 when the dose cap or the session
    holds fewer than 8; intervals: 8-12 x 100 faster than threshold (x 50 when the dose cap holds 100s under 8),
    20 s rest. The set's work at most cap_u (the dose cap); short: the fewest reps (the taper and race week).
    None when even the smallest set does not fit. Live-test B1 (test_plan_live_tri.SwimThresholdAtTheHeldStart: a
    synthetic triathlete at 4420 m a week, targets the start in whole 100 m, 4400 m: a dose cap of 792 m) had no
    threshold swim in the whole plan."""
    sr = swim_rules(rules)
    q = sr[role]
    lo, hi = (int(x) for x in q["reps"])
    least = int(q.get("min_reps", lo))
    reps_rest: Optional[Tuple[float, int, float]] = None
    for rep in (float(q["rep_u"]),) if role == "threshold" else tuple(float(x) for x in q["rep_u"]):
        n = lo if short else min(hi, int(cap_u // rep))
        if n * rep > cap_u + 1e-9 or n < lo:
            n = min(lo, int((cap_u + 1e-9) // rep))  # the dose cap holds fewer: down to least
        if n >= least and n * rep <= cap_u + 1e-9:
            if role == "threshold":
                rest = float(q["rest_s"][1] if n >= int(q["rest_10_from_reps"]) else q["rest_s"][0])
            else:
                rest = float(q["rest_s"])
            reps_rest = (rep, n, rest)
            break
    if reps_rest is None:
        return None
    rep, n, rest = reps_rest
    while True:
        wu, cd, easy = _wrap(size_u, n * rep)
        if easy >= 0 or n <= least:
            break
        n -= 1
    if easy < 0:
        return None
    steps: List[pe.Step] = [_st("warmup", wu, setup, "easy")]
    if easy > 0:
        steps.append(_st("interval", easy, setup, "easy"))
    steps.append(pe.Step("repeat", times=n, children=(_st("interval", rep, setup, role), _rest(rest))))
    steps.append(_st("cooldown", cd, setup, "easy"))
    return tuple(steps)


def session_m(steps: Sequence[pe.Step]) -> float:
    total = 0.0
    for st in steps:
        if st.kind == "repeat":
            total += st.times * session_m(st.children)
        elif st.end == "distance":
            total += st.value
    return round(total, 2)


def step_seconds(st: pe.Step, setup: SwimSetup, rules: Mapping[str, Any]) -> float:
    if st.kind == "repeat":
        return st.times * math.fsum(step_seconds(c, setup, rules) for c in st.children)
    if st.end == "time":
        return float(st.value)
    return float(st.value) / speed(st.band, setup, rules)


def swim_seconds(s: pe.Session, setup: SwimSetup, rules: Mapping[str, Any]) -> float:
    """A swim's estimated time (s): its steps at their speeds, rests included."""
    return math.fsum(step_seconds(st, setup, rules) for st in s.steps)


def make_swim(day: dt.date, role: str, steps: Tuple[pe.Step, ...], key: Optional[str] = None) -> pe.Session:
    return pe.Session(key or pe.session_key(day, SPEC.slot), day, role, pe.Meters(session_m(steps)), steps, sport=SPORT)


def build_session(
    day: dt.date,
    role: str,
    size_m: float,
    ctx: pe.Context,
    cap_m: float = 0.0,
    short: bool = False,
    key: Optional[str] = None,
    small: bool = False,
) -> Optional[pe.Session]:
    """A swim of `role` of about size_m metres on `day` (None: it does not fit). small: a race week's easy opener
    (easy_steps' x 100)."""
    setup = setup_of_ctx(ctx)
    rules = ctx.rules
    size_u = _units(size_m, setup)
    steps: Optional[Tuple[pe.Step, ...]]
    if role == "long":
        steps = long_steps(size_u, setup)
    elif role == "technique":
        steps = technique_steps(size_u, setup, rules)
    elif role in QUALITY_SWIMS:
        steps = quality_steps(role, size_u, _units(cap_m, setup, 50.0), setup, rules, short)
    else:
        steps = easy_steps(size_u, setup, rules, small)
    return make_swim(day, role, steps, key) if steps else None


def race_session(inputs: pe.PlanInputs) -> pe.Session:
    d = inputs.race_date
    return pe.Session(
        pe.session_key(d, "race"),
        d,
        "race",
        inputs.race_m,
        (pe.Step("interval", "distance", float(inputs.race_m), "race"),),
        sport=SPORT,
    )
