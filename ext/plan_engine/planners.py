"""The one entry to the other planners (plan_engine._planner), their protocols, and small rule lookups.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING, Any, Dict, List, Literal, Mapping, Optional, Protocol, Tuple, overload

from plan_engine.rules import DISTANCES

if TYPE_CHECKING:
    from plan_engine.inputs import PlanInputs, Snapshot
    from plan_engine.sessions import Session
    from plan_engine.weeks import BWindow, Context, Week


# --- the other planners --------------------------------------------------------------------------------------
#
# plan_engine reaches the other planners through _planner() only. Each of them imports plan_engine, so a top-level
# import would be a cycle; and a run plan must not load the multisport modules (the lab bundle's closure,
# lab/make_bundle.py --check, is the run planner's). _planner() imports only the module it is asked for, and the
# protocols below say what plan_engine calls in each: mypy checks every module against its protocol in _planner(),
# so a call site keeps its types. test_plan_dispatch holds both: no other function here imports a planner, and a
# run plan leaves plan_multi, plan_ride, plan_swim, plan_fitness and plan_bike unloaded.


class _FitnessPlanner(Protocol):
    """plan_fitness: a fitness plan (goal other than race)."""

    def echo(self, i: PlanInputs, race_echo: Mapping[str, Any]) -> Dict[str, Any]: ...

    def skeleton(
        self,
        inputs: PlanInputs,
        today: dt.date,
        rules: Mapping[str, Any],
        first: Optional[dt.date] = ...,
    ) -> Tuple[List[Week], List[BWindow], List[Dict[str, Any]]]: ...

    def check_inputs(self, i: PlanInputs) -> None: ...

    def build(
        self,
        inputs: PlanInputs,
        snap: Snapshot,
        rules: Mapping[str, Any] = ...,
        *,
        what_if_runs: bool = ...,
        born: Optional[dt.date] = ...,
        history: Optional[Mapping[str, Any]] = ...,
    ) -> Dict[str, Any]: ...

    def assess(self, inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any] = ...) -> Dict[str, Any]: ...


class _MultiPlanner(Protocol):
    """plan_multi: a race of another sport, or a plan that schedules other sports (multisport())."""

    def check_inputs(self, i: PlanInputs) -> None: ...

    def build_multi(
        self,
        inputs: PlanInputs,
        snap: Snapshot,
        rules: Mapping[str, Any] = ...,
        *,
        what_if_runs: bool = ...,
        born: Optional[dt.date] = ...,
        history: Optional[Mapping[str, Any]] = ...,
    ) -> Dict[str, Any]: ...

    def combined(self, i: PlanInputs) -> bool: ...

    def assess_multi(self, inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any] = ...) -> Dict[str, Any]: ...


class _SwimPlanner(Protocol):
    """plan_swim: a swim's load and a swim race's goal bounds."""

    def session_load(self, s: Session, ctx: Context) -> float: ...

    def goal_bounds(self, inputs: PlanInputs, rules: Mapping[str, Any] = ...) -> Tuple[int, int]: ...


class _RidePlanner(Protocol):
    """plan_ride: the bike planner (a bike plan's quality rides a week)."""

    def bike_quality(self, i: PlanInputs) -> int: ...


class _BikeRules(Protocol):
    """plan_bike: the ride rules (a bike event's duration bounds)."""

    @property
    def RULES(self) -> Mapping[str, Any]: ...


@overload
def _planner(name: Literal["fitness"]) -> _FitnessPlanner: ...
@overload
def _planner(name: Literal["multi"]) -> _MultiPlanner: ...
@overload
def _planner(name: Literal["swim"]) -> _SwimPlanner: ...
@overload
def _planner(name: Literal["ride"]) -> _RidePlanner: ...
@overload
def _planner(name: Literal["bike"]) -> _BikeRules: ...
def _planner(name: str) -> object:
    """The planner module `name` (imported on first use; see above)."""
    if name == "fitness":
        import plan_fitness

        fitness: _FitnessPlanner = plan_fitness
        return fitness
    if name == "multi":
        import plan_multi

        multi: _MultiPlanner = plan_multi
        return multi
    if name == "swim":
        import plan_swim

        swim: _SwimPlanner = plan_swim
        return swim
    if name == "ride":
        import plan_ride

        ride: _RidePlanner = plan_ride
        return ride
    if name == "bike":
        import plan_bike

        bike: _BikeRules = plan_bike
        return bike
    raise ValueError(f"no planner {name!r}")


def multisport(i: PlanInputs) -> bool:
    """v4: a plan another planner builds (plan_multi): a race of another sport, or other sports scheduled."""
    return i.sport != "run" or i.sports != ("run",) or i.goal != "race"


def long_run_weekday(inputs: PlanInputs) -> int:
    """Rule 6: the weekday the long runs go on. The long-run day, or, when it is a rest day or not a run day,
    the run day nearest to it within the week (the later of two equally near)."""
    run_days = set(inputs.run_days) - set(inputs.rest_days)
    if inputs.long_run_day in run_days or not run_days:
        return inputs.long_run_day
    return min(run_days, key=lambda d: (abs(d - inputs.long_run_day), -d))


def by_distance(rules: Mapping[str, Any], distance: str, key: str) -> Any:
    """rules[key], or the race distance's own value of it (rules "by_distance")."""
    own = (rules.get("by_distance") or {}).get(distance) or {}
    return own[key] if key in own else rules[key]


def rules_for(rules: Mapping[str, Any], inputs: PlanInputs) -> Mapping[str, Any]:
    """`rules` with the race distance's own values (rules "by_distance" of inputs.rules_distance) in place of
    the general ones, so every rule reads its distance's number (a 5K's taper, long-run cap, quality mix, ...).
    The same mapping when the distance has none; applying it twice changes nothing."""
    own = (rules.get("by_distance") or {}).get(inputs.rules_distance) or {}
    if all(k in rules and rules[k] == v for k, v in own.items()):
        return rules
    merged = dict(rules)
    merged.update(own)
    return merged


def hms(seconds: int) -> str:
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def mp_label(inputs: PlanInputs) -> str:
    """How a plan's structure text names its "mp" band (Paces.mp_label): "mp" (marathon pace) for a race of the
    marathon's length (the preset, or a custom race of 42.195 km, which plans as the preset does), "race pace" for
    any other (a half's, 10K's, 5K's, custom race's or shorter triathlon run's race-pace steps and sessions are at
    that race's own pace)."""
    return "mp" if abs(float(inputs.race_m) - float(DISTANCES["marathon"])) < 0.5 else "race pace"
