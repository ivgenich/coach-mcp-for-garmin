"""The engine-based reward for the plan-edit task (lab/README.md step 1, lab/spec.md "Scoring").

reward(case, completion_text, expected_edits) -> float

  0.0  the completion is not a JSON list of edits (prose, code fences, an empty string, an unknown kind or field,
       a bad date or number): ext/plan_tools.parse_overrides refuses it, or the engine raises PlanError
  0.2  it parses, but the engine refuses an edit (overrides.refused) or an invariant fails
  0.5  the engine accepts every edit, but the plan differs from the expected one
  1.0  the engine accepts every edit and the plan has the same effect as the expected edits (same_effect)

The answer [] (no edits):
  expected []   ("cannot be done safely")  ->  [] scores 1.0
  expected []   and a non-empty answer     ->  0.2 if the engine refuses it, 0.0 if the engine lets it through:
                                               it changed the plan when the right answer was to change nothing
  expected edits ("doable")  and []        ->  0.0: doing nothing for a doable request earns nothing, so always
                                               answering [] (the obvious reward hack) scores only the share of
                                               negatives in the data

Effects, not edit lists, are compared: two different edit lists that lead to the same plan both score 1.0.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Mapping, Sequence, Tuple, Union

import plan_cases
from plan_cases import PlanCase, pe

import plan_tools as pt  # imports in about 0.1 s, standard library only (no MCP, Garmin or database)

Edits = Union[str, Sequence[Mapping[str, Any]]]

PARSE_FAIL, REFUSED, OTHER_EFFECT, SAME_EFFECT = 0.0, 0.2, 0.5, 1.0


class BadLabel(ValueError):
    """The expected edits of an example are themselves refused by the engine (a broken label, not a model error)."""


def parse_completion(text: str) -> Tuple[pe.Override, ...]:
    """The model's text as engine edits. Raises plan_tools.BadInput. Stricter than parse_overrides on one
    point: the text must be a JSON list, so an empty completion is not read as []."""
    stripped = (text or "").strip()
    if not stripped.startswith("["):
        raise pt.BadInput("the answer must be a JSON list of edits")
    return pt.parse_overrides(stripped)


def _as_json(edits: Edits) -> str:
    return edits if isinstance(edits, str) else json.dumps(list(edits))


def effect(plan: Mapping[str, Any]) -> Tuple[Any, ...]:
    """What an edit changes, in a form two plans can be compared by: per week its Monday and planned km, and
    per session its date, role, km and sport. Keys, pace text and step structure are left out (a moved session
    keeps its old key; the steps follow from role and km)."""
    return tuple(
        (
            w["start"],
            w["planned_km"],
            tuple((s["date"], s["role"], s["km"], s.get("sport", "run")) for s in w["sessions"]),
        )
        for w in plan["weeks"]
    )


def effect_fingerprint(plan: Mapping[str, Any]) -> str:
    text = json.dumps(effect(plan), separators=(",", ":"))
    return hashlib.sha256(text.encode("ascii")).hexdigest()[:16]


def same_effect(plan_a: Mapping[str, Any], plan_b: Mapping[str, Any]) -> bool:
    return effect(plan_a) == effect(plan_b)


def engine_ok(plan: Mapping[str, Any]) -> bool:
    """Every edit applied and every invariant holds (check_invariants, as the README says)."""
    return not plan["overrides"]["refused"] and all(i["ok"] for i in pe.check_invariants(plan))


_expected_cache: Dict[Tuple[str, str], Dict[str, Any]] = {}


def expected_plan(case: PlanCase, expected_edits: Edits) -> Dict[str, Any]:
    """The plan the expected edits give (cached: GRPO scores many completions against one label)."""
    key = (case.case_id, _as_json(expected_edits))
    if key not in _expected_cache:
        plan = plan_cases.build(case, pt.parse_overrides(key[1]))
        if not engine_ok(plan):
            raise BadLabel(f"{case.case_id}: the expected edits {key[1]} are refused: {plan['overrides']['refused']}")
        _expected_cache[key] = plan
    return _expected_cache[key]


def reward(case: PlanCase, completion_text: str, expected_edits: Edits) -> float:
    must_refuse = not pt.parse_overrides(_as_json(expected_edits))
    target = None if must_refuse else expected_plan(case, expected_edits)  # checks the label first (cached)
    try:
        edits = parse_completion(completion_text)
    except pt.BadInput:
        return PARSE_FAIL
    if not edits:
        return SAME_EFFECT if must_refuse else PARSE_FAIL
    try:
        plan = plan_cases.build(case, edits)
    except pe.PlanError:
        return PARSE_FAIL
    if not engine_ok(plan):
        return REFUSED
    if target is None:
        return PARSE_FAIL  # must refuse: the engine let a change through where nothing should change
    return SAME_EFFECT if same_effect(plan, target) else OTHER_EFFECT


def explain(case: PlanCase, completion_text: str) -> Dict[str, Any]:
    """For debugging a score: what the engine did with a completion (applied, refused, failed invariants)."""
    try:
        edits = parse_completion(completion_text)
    except pt.BadInput as exc:
        return {"parse_error": str(exc)}
    plan = plan_cases.build(case, edits)
    failed: List[Dict[str, Any]] = [i for i in pe.check_invariants(plan) if not i["ok"]]
    return {
        "applied": plan["overrides"]["applied"],
        "refused": plan["overrides"]["refused"],
        "failed_invariants": failed,
        "effect": effect_fingerprint(plan),
    }
