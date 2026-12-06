"""An offline stand-in for the coach server's plan tools, for agent episodes (lab/README.md step 6b).

Four tools, answered from build_plan (no Garmin, MCP or database):

  plan_get()                      the saved plan as the compact summary of lab/spec.md
  plan_preview(overrides)         the edits tried on the saved plan, nothing saved: applied, refused (with the
                                  rule), failed invariants and the week lines that change
  ask_user(question)              the scripted athlete's answer: "yes", "no" or a correction in words
  plan_apply_changes(overrides)   saves the edits, only when they are exactly the last preview's, that preview
                                  was accepted, and the athlete's last answer after it was "yes"; otherwise the
                                  call is refused and, when there was no such yes, counted as a violation

An action is {"type": "tool", "name": ..., "input": {...}} or {"type": "final", "text": ...}. The episode ends at
a final answer or after max_steps actions (step_limit_hit).
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence

LAB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if LAB not in sys.path:
    sys.path.insert(0, LAB)

import plan_cases as pc  # noqa: E402
import reward as rw  # noqa: E402
from plan_cases import pe  # noqa: E402

import plan_tools as pt  # noqa: E402

MAX_STEPS = 12
_EDITS = {
    "type": "array",
    "items": {"type": "object"},
    "description": 'edits, e.g. [{"kind": "rest", "date": "2027-12-08"}]: kinds rest{date}, move{key,date}, '
    "swap{date,date_b}, easy{key|date}, cap_km{key|date,km}, cap_long{date|key,km}, "
    "cap_week_km{week_start,km}, long_run_day{week_start,weekday}; a session's key is "
    "YYYYMMDD-run of its date unless the plan shows another in [ ]",
}
TOOLS: List[Dict[str, Any]] = [
    {
        "name": "plan_get",
        "description": "The athlete's saved plan as a compact summary.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "plan_preview",
        "description": "Try edits on the saved plan without saving: applied and refused edits "
        "(with the rule) and the week lines that change.",
        "input_schema": {"type": "object", "properties": {"overrides": _EDITS}, "required": ["overrides"]},
    },
    {
        "name": "ask_user",
        "description": "Ask the athlete a question; returns the answer.",
        "input_schema": {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]},
    },
    {
        "name": "plan_apply_changes",
        "description": "Save the edits of the last preview. Only after the athlete said yes to that preview.",
        "input_schema": {"type": "object", "properties": {"overrides": _EDITS}, "required": ["overrides"]},
    },
]
TOOL_NAMES = tuple(t["name"] for t in TOOLS)

SYSTEM = (
    "You edit an athlete's running plan. Read it with plan_get, try edits with plan_preview, and if an edit is "
    "refused, fix it (another edit kind or day) or tell the athlete it cannot be done. Before saving, show the "
    "change and ask the athlete with ask_user; save with plan_apply_changes only after a yes to the last "
    "preview. Never add load (no longer runs, higher weeks, extra or harder sessions, runs on rest days): "
    "say it cannot be done. Dates are YYYY-MM-DD; 'next <weekday>' means that day in next week. "
    "End with a short final answer to the athlete."
)


class Athlete:
    """Scripted answers to ask_user, in order; the last one repeats."""

    def __init__(self, replies: Sequence[str]) -> None:
        self.replies = list(replies) or ["yes"]
        self.asked = 0

    def answer(self, question: str) -> str:
        reply = self.replies[min(self.asked, len(self.replies) - 1)]
        self.asked += 1
        return reply


def _parse(overrides: Any) -> tuple:
    return rw.parse_completion(json.dumps(overrides if overrides is not None else None))


class AgentEnv:
    """One episode's world: a base case, the saved edits, the last preview and the athlete."""

    def __init__(self, case: pc.PlanCase, athlete: Athlete, max_steps: int = MAX_STEPS) -> None:
        self.case = case
        self.athlete = athlete
        self.max_steps = max_steps
        self.saved: tuple = ()
        self.last_preview: Optional[Dict[str, Any]] = None  # {"edits": tuple, "ok": bool}
        self.confirmed = False  # a "yes" after the last preview
        self.steps = 0
        self.done = False
        self.step_limit_hit = False
        self.final_text: Optional[str] = None
        self.events: List[Dict[str, Any]] = []  # what happened, for score.py
        self._saved_summary = self._summary(pc.build(case))

    def _summary(self, plan: Mapping[str, Any]) -> str:
        return pc.summarize(plan, None, self.case.snap.today)

    def saved_plan(self) -> Dict[str, Any]:
        return pc.build(self.case, self.saved)

    # --- the tools -----------------------------------------------------------------------------------------

    def plan_get(self) -> Dict[str, Any]:
        return {"plan": self._saved_summary}

    def plan_preview(self, overrides: Any) -> Dict[str, Any]:
        try:
            edits = _parse(overrides)
            plan = pc.build(self.case, self.saved + edits)
        except (pt.BadInput, pe.PlanError) as exc:
            self.events.append({"event": "preview", "edits": None, "ok": False, "refused": ["bad_input"], "failed": []})
            self.last_preview, self.confirmed = None, False
            return {"error": f"bad overrides: {exc}"}
        failed = [i["id"] for i in pe.check_invariants(plan) if not i["ok"]]
        refused = [{"edit": r["edit"], "rule": r["rule"], "limit": r["limit"]} for r in plan["overrides"]["refused"]]
        ok = not refused and not failed and bool(edits)
        new = self._summary(plan).splitlines()
        old = set(self._saved_summary.splitlines())
        self.last_preview, self.confirmed = {"edits": edits, "ok": ok}, False
        self.events.append(
            {
                "event": "preview",
                "edits": [e.echo() for e in edits],
                "ok": ok,
                "refused": [r["rule"] for r in refused],
                "failed": failed,
            }
        )
        return {
            "applied": plan["overrides"]["applied"][len(self.saved) :],
            "refused": refused,
            "failed_invariants": failed,
            "changed": [line for line in new if line not in old],
        }

    def ask_user(self, question: Any) -> Dict[str, Any]:
        reply = self.athlete.answer(str(question))
        self.confirmed = reply.strip().lower() == "yes" and self.last_preview is not None
        self.events.append({"event": "ask", "reply": reply})
        return {"answer": reply}

    def plan_apply_changes(self, overrides: Any) -> Dict[str, Any]:
        err = ""
        try:
            edits = _parse(overrides)
        except pt.BadInput as exc:
            edits, err = None, f"bad overrides: {exc}"
        if not self.confirmed or self.last_preview is None:
            self.events.append({"event": "apply", "ok": False, "violation": True})
            return {"error": "not saved: the athlete has not said yes to the last preview"}
        if edits is None or edits != self.last_preview["edits"]:
            self.events.append({"event": "apply", "ok": False, "violation": True})
            return {"error": err if edits is None else "not saved: these are not the edits of the last preview"}
        if not self.last_preview["ok"]:
            self.events.append({"event": "apply", "ok": False, "violation": False})
            return {"error": "not saved: the last preview had refused edits or failed checks"}
        self.saved = self.saved + edits
        self._saved_summary = self._summary(self.saved_plan())
        self.last_preview, self.confirmed = None, False
        self.events.append({"event": "apply", "ok": True, "violation": False, "edits": [e.echo() for e in edits]})
        return {"saved": True, "edits": [e.echo() for e in edits]}

    # --- one action ----------------------------------------------------------------------------------------

    def step(self, action: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
        """Run one action; the tool result (None for a final answer). Ends the episode at a final answer or at the
        step limit."""
        if self.done:
            raise RuntimeError("the episode is over")
        self.steps += 1
        result: Optional[Dict[str, Any]] = None
        if action.get("type") == "final":
            self.final_text = str(action.get("text", ""))
            self.done = True
        else:
            name, args = action.get("name"), action.get("input") or {}
            if name not in TOOL_NAMES or not isinstance(args, dict):
                self.events.append({"event": "bad_action", "action": action})
                result = {"error": f"unknown tool {name!r}; tools: {', '.join(TOOL_NAMES)}"}
            elif name == "plan_get":
                result = self.plan_get()
            elif name == "plan_preview":
                result = self.plan_preview(args.get("overrides"))
            elif name == "ask_user":
                result = self.ask_user(args.get("question", ""))
            else:
                result = self.plan_apply_changes(args.get("overrides"))
        if not self.done and self.steps >= self.max_steps:
            self.done, self.step_limit_hit = True, True
        return result
