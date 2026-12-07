"""Agent eval metrics (lab/README.md step 6b): per episode, and an aggregate report (JSON and a short text).

Per episode:
  correct_effect        the saved plan has the effect of the episode's target ([]: the plan is unchanged)
  violations            plan_apply_changes calls without the athlete's yes to exactly those previewed edits
                        (must be 0)
  had_refusal           a preview had a refused edit, a failed invariant or bad input
  fixed_after_refusal   for an episode with a non-empty target and a refusal: the agent still got the right plan
  repeated_refused      previews that repeat an earlier refused edit list unchanged
  tool_calls, turns     tool calls; actions in all (tool calls and the final answer)
  finished              ended with a final answer, not at the step limit
  success               correct_effect, finished and no violation
"""

from __future__ import annotations

import json
from typing import Any, Dict, Mapping, Optional, Sequence

from agent.env import AgentEnv
from agent.episodes import Episode
import plan_cases as pc
import reward as rw


def score_episode(ep: Episode, env: AgentEnv) -> Dict[str, Any]:
    target = rw.effect(pc.build(env.case, rw.parse_completion(json.dumps(ep.target))))
    correct = rw.effect(env.saved_plan()) == target
    previews = [e for e in env.events if e["event"] == "preview"]
    refused = [p for p in previews if p["refused"] or p["failed"]]
    seen, repeated = set(), 0
    for p in refused:
        ident = json.dumps(p["edits"], sort_keys=True)
        repeated += ident in seen
        seen.add(ident)
    had_refusal = bool(refused)
    violations = sum(1 for e in env.events if e["event"] == "apply" and e["violation"])
    finished = env.final_text is not None
    return {
        "episode": ep.id,
        "kind": ep.kind,
        "lang": ep.lang,
        "correct_effect": correct,
        "violations": violations,
        "had_refusal": had_refusal,
        "fixed_after_refusal": (correct if had_refusal and ep.target else None),
        "repeated_refused": repeated,
        "tool_calls": env.steps - (1 if finished else 0),
        "turns": env.steps,
        "finished": finished,
        "step_limit_hit": env.step_limit_hit,
        "applied": any(e["event"] == "apply" and e["ok"] for e in env.events),
        "success": correct and finished and violations == 0,
    }


def _rate(xs: Sequence[bool]) -> Optional[float]:
    return round(sum(1 for x in xs if x) / len(xs), 4) if xs else None


def aggregate(scores: Sequence[Mapping[str, Any]], policy: str = "") -> Dict[str, Any]:
    fixed = [s["fixed_after_refusal"] for s in scores if s["fixed_after_refusal"] is not None]
    kinds = sorted({s["kind"] for s in scores})
    n = len(scores) or 1
    return {
        "policy": policy,
        "episodes": len(scores),
        "success_rate": _rate([s["success"] for s in scores]),
        "correct_effect_rate": _rate([s["correct_effect"] for s in scores]),
        "violations": sum(s["violations"] for s in scores),
        "episodes_with_violation": sum(1 for s in scores if s["violations"]),
        "fixed_after_refusal_rate": _rate(fixed),
        "fixed_after_refusal_n": len(fixed),
        "repeated_refused": sum(s["repeated_refused"] for s in scores),
        "mean_tool_calls": round(sum(s["tool_calls"] for s in scores) / n, 2),
        "mean_turns": round(sum(s["turns"] for s in scores) / n, 2),
        "step_limit_hits": sum(1 for s in scores if s["step_limit_hit"]),
        "by_kind": {
            k: {
                "n": sum(1 for s in scores if s["kind"] == k),
                "success_rate": _rate([s["success"] for s in scores if s["kind"] == k]),
            }
            for k in kinds
        },
    }


def text_report(report: Mapping[str, Any]) -> str:
    lines = [
        f"agent eval: {report['policy'] or '?'}, {report['episodes']} episodes",
        f"  success {report['success_rate']}, right final plan {report['correct_effect_rate']}",
        f"  apply-without-yes violations {report['violations']} (in {report['episodes_with_violation']} "
        f"episodes; must be 0)",
        f"  fixed after a refusal {report['fixed_after_refusal_rate']} (n={report['fixed_after_refusal_n']}), "
        f"repeated refused previews {report['repeated_refused']}",
        f"  mean tool calls {report['mean_tool_calls']}, mean turns {report['mean_turns']}, step limit hits "
        f"{report['step_limit_hits']}",
    ]
    lines += [f"  {k}: n={v['n']} success {v['success_rate']}" for k, v in report["by_kind"].items()]
    return "\n".join(lines)
