"""The plans of an A race that is not a run (v4): one entry point per question, handed to that sport's planner.

plan_engine.build_plan, check_inputs and assess keep their run code paths exactly and call these only when
inputs.sport is not "run". Step C (swim) adds this module in its smallest form, routing a swim A race to
plan_swim; step B (bike) owns the shared coordinator (build_multi for a bike A race, later the triathlon of
step D), and its version of this module wins at the merge, with the swim route added to it.

Pure and standard library only.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, Mapping, Optional

import plan_engine as pe
import plan_sports

TEXT_SPORT = "sport must be run or swim"


def _planner(sport: str) -> Any:
    if sport == "swim":
        import plan_swim
        return plan_swim
    raise pe.PlanError(TEXT_SPORT)


def check_inputs(inputs: pe.PlanInputs) -> None:
    """The A race's own input checks (PlanError with a fixed text)."""
    if inputs.sport not in plan_sports.SPORTS:
        raise pe.PlanError(TEXT_SPORT)
    _planner(inputs.sport).check_inputs(inputs)


def build_multi(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES, *,
                what_if_runs: bool = True, born: Optional[dt.date] = None,
                history: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """build_plan for an A race of another sport: the same answer shape ("_check" included)."""
    check_inputs(inputs)
    planner = _planner(inputs.sport)
    plan: Dict[str, Any] = planner.build(inputs, snap, rules, what_if_runs=what_if_runs, born=born, history=history)
    return plan


def assess(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES) -> Dict[str, Any]:
    """plan_assess for an A race of another sport."""
    check_inputs(inputs)
    answer: Dict[str, Any] = _planner(inputs.sport).assess(inputs, snap, rules)
    return answer
