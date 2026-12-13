"""The what-if's parts (plan_engine, Engine v1 item 10 and v4 step E) that build no plan: the goal variants' delta,
the checks a variant changes, an unchanged variant, and a bike or swim plan's units, goal bounds and quality.
what_if and what_if_sport build the variants with build_plan and stay with it in __init__.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Tuple

from plan_engine.rules import RULES
from plan_engine.planners import _planner
from plan_engine.inputs import PlanInputs


def what_if_goal_delta(inputs: PlanInputs, rules: Mapping[str, Any] = RULES) -> Tuple[int, Tuple[str, str]]:
    """The goal variants' delta (s) and their names: a marathon or half 5 min (goal_minus_5min, goal_plus_5min); a
    5K, 10K or custom race goal_delta_share of the goal, rounded to goal_delta_round_s and at least that
    (goal_minus_5pct, goal_plus_5pct)."""
    w = rules["what_if"]
    if inputs.race_distance in ("half", "marathon") or not inputs.goal_time_s:
        return int(w["goal_delta_s"]), ("goal_minus_5min", "goal_plus_5min")
    step = int(w["goal_delta_round_s"])
    delta = max(step, int(round(inputs.goal_time_s * float(w["goal_delta_share"]) / step)) * step)
    pct = round(float(w["goal_delta_share"]) * 100)
    return delta, (f"goal_minus_{pct}pct", f"goal_plus_{pct}pct")


def checks_changed(base: Mapping[str, Any], other: Mapping[str, Any]) -> Dict[str, List[str]]:
    """A what-if variant's feasibility checks against the base plan's (app test 7e: a variant turned the verdict
    ambitious with nothing to say why): checks_failed, the ids of the checks the base passes and the variant
    fails; checks_passed, the other way round. Each id with its sport ("bike.peak_min") in a plan of several
    sports, as the checks carry it."""

    def ok(plan: Mapping[str, Any]) -> Dict[str, bool]:
        return {
            (f"{c['sport']}.{c['id']}" if c.get("sport") else str(c["id"])): bool(c.get("ok"))
            for c in (plan.get("feasibility") or {}).get("checks") or []
        }

    b, o = ok(base), ok(other)
    return {
        "checks_failed": sorted(k for k, v in o.items() if not v and b.get(k, True)),
        "checks_passed": sorted(k for k, v in o.items() if v and not b.get(k, True)),
    }


def what_if_unchanged(base: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """1.2: True when a what-if variant's plan changes nothing the athlete would see: the same weeks, session for
    session, the same verdict and the same warnings. Such a variant is left out of a bike, swim or multisport
    plan's what_if (the run plan's variants are unchanged, rules v1)."""
    return (
        other["weeks"] == base["weeks"]
        and other["feasibility"]["verdict"] == base["feasibility"]["verdict"]
        and {w["id"] for w in other["warnings"]} == {w["id"] for w in base["warnings"]}
    )


WHAT_IF_SPORT_UNITS: Dict[str, Tuple[str, str, str]] = {
    "bike": ("min", "peak_min", "peak_long_min"),
    "swim": ("m", "peak_m", "peak_long_m"),
}


def _sport_goal_bounds(inputs: PlanInputs) -> Tuple[int, int]:
    if inputs.sport == "swim":
        return _planner("swim").goal_bounds(inputs)
    lo, hi = (int(x) for x in _planner("bike").RULES["event_s"])
    return lo, hi


def _sport_quality(inputs: PlanInputs) -> Tuple[str, int]:
    if inputs.sport == "swim":
        return "swim_quality", int(inputs.swim_quality)
    return "bike_quality", int(_planner("ride").bike_quality(inputs))
