"""Daily rules v6 (RULES_V6=on, off by default; 1.4.5): a check-in's cap carried over, and the race day.

Applied to a finished v5 status, so v6 is v5 plus these two rules and nothing else, and v5 never reads this module's
constants. With the default (RULES_V6=shadow) only carry() runs, for the shadow's log line (finish.shadow_v6).

1. A carried cap (checkin.carried_caps) acts on the code v5 left as the same cap of v5 does: rest makes it rest, no_hard
   is the pain table. So a code only moves down.
2. On the date of a race of the active plan, as_planned and no_planned_workout become race_day, when no cap applies.
   Every code that holds a caution stays, and so does done_today: the rule never takes a warning away. The day
   before has no rule, only race_note.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from daily_status.consts import (
    CAP_ADVICE_NOSE_THROAT_EN,
    CAP_ADVICE_REST_EN,
    CAP_REST,
    PAIN_CAP_ADVICE_CHECKIN_EN,
    PLAN_SWAP_CAPS,
)
from daily_status.rules import (
    _put_after,
    pain_capped,
    recommendation_en,
)

RULES_VERSION_V6 = 6
RACE_DAY = "race_day"
RACE_DAY_FROM = frozenset({"as_planned", "no_planned_workout"})
CARRIED_PAIN = "carried_pain"  # checkin.CARRY_SOURCE_PAIN
# After the cap's own v5 advice.
CARRIED_EN = " This is carried over from the check-in of {date}: check in today, {field} included, to update it."
# The entry of "missing" when the check-in is on and the earlier check-ins could not be read: a cap may be carried
# that the answer does not know of.
MISSING_EARLIER = "checkin_earlier"


def carry(
    code: str, level: str, today: Optional[List[Dict[str, Any]]], hard_left: bool, carried: Sequence[Mapping[str, Any]]
) -> Tuple[str, List[Dict[str, Any]]]:
    """(the code after the carried caps, the caps as the answer lists them), from the code v5 left."""
    items = []
    for item in carried:
        pain = item["source"] == CARRIED_PAIN
        new = CAP_REST if item["cap"] == CAP_REST else pain_capped(code, level, today, hard_left)
        advice = CAP_ADVICE_REST_EN if item["cap"] == CAP_REST else CAP_ADVICE_NOSE_THROAT_EN
        advice = PAIN_CAP_ADVICE_CHECKIN_EN if pain else advice
        advice += CARRIED_EN.format(date=item["from"], field="pain" if pain else "symptoms")
        items.append({**item, "changed": new != code, "advice_en": advice})
        code = new
    return code, items


def apply_v6(
    status: Dict[str, Any],
    carried: Sequence[Mapping[str, Any]],
    planned: Optional[List[Dict[str, Any]]],
    hard_left: bool,
    swap_key: Optional[str],
    races: Sequence[Mapping[str, Any]],
) -> None:
    """Rules v6 on a status that v5's apply_caps has finished, in place: rules_version 6, the carried caps after v5's
    in "caps" (each also with "from" and "days"), and the race day. Flags, level and in_range are never touched."""
    status["rules_version"] = RULES_VERSION_V6
    today = planned if planned is not None else status.get("today")
    before = str(status.get("recommendation"))
    code, items = carry(before, str(status.get("level")), today, hard_left, carried)
    if items:
        base = status.get("recommendation_uncapped", before)
        caps = list(status.get("caps") or []) + items
        _put_after(status, "recommendation_en", {"recommendation_uncapped": base, "caps": caps})
        if swap_key and any(i["cap"] in PLAN_SWAP_CAPS for i in items):
            status["plan_swap"] = {"rule": "A8", "workout_key": swap_key, "next": "plan_review_week"}
    race_today = any(r.get("days_to") == 0 and not isinstance(r.get("days_to"), bool) for r in races)
    if race_today and "caps" not in status and code in RACE_DAY_FROM:
        code = RACE_DAY
    if code != before:
        status["recommendation"] = code
        status["recommendation_en"] = recommendation_en(code, today)
