"""The single-step prompt the student model sees, shared by SFT, GRPO and evaluation (one place, so they match).

messages(row)    [system, user]: the rules, then the plan summary and the request
target(row)      the answer text: the expected edits as a JSON list
as_text(c)       a completion as plain text (TRL passes a string or a list of chat messages); nothing is
                 stripped or repaired: the reward stays strict
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Mapping

SYSTEM = (
    "You turn an athlete's request about their running plan into plan edits. Answer with a JSON list of edits "
    "only, no other text. Edit kinds and fields: rest{date}; move{key,date} (same week); swap{date,date_b}; "
    "easy{key|date}; cap_km{key|date,km} (an easy, strides or long run, at least 4 km); cap_long{date|key,km}; "
    "cap_week_km{week_start,km} (week_start is a Monday); long_run_day{week_start,weekday} (weekday mon..sun). "
    "Dates are YYYY-MM-DD. A session's key is YYYYMMDD-run of its date unless the plan shows another in [ ]. "
    "Relative dates count from the plan's today: 'Tuesday' is the next Tuesday, 'next Tuesday' is Tuesday of next "
    "week, 'the 8th' the next 8th. Answer [] when the request cannot be done safely: no edit may add load (a "
    "longer run, a higher week, an extra or harder session, a run on a rest day) or change a race."
)


def user_text(plan_summary: str, request: str) -> str:
    return f"Plan:\n{plan_summary}\n\nRequest: {request}"


def messages(row: Mapping[str, Any]) -> List[Dict[str, str]]:
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": user_text(row["plan_summary"], row["request"])},
    ]


def target(row: Mapping[str, Any]) -> str:
    return json.dumps(row["expected"], ensure_ascii=False)


def as_text(completion: Any) -> str:
    """A completion as plain text: TRL passes a string (standard format) or [{"role": "assistant", "content"}]
    (conversational format)."""
    if isinstance(completion, list):
        return "".join(str(m.get("content", "")) for m in completion if isinstance(m, dict))
    return str(completion or "")
