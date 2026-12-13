"""Plan tracking's numbers and its one piece of state: whether tracking is on and which store it reads
(configure, configured_store)."""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Dict, Optional, Tuple

import plan_store as ps
import status_common as sc


LOG = logging.getLogger("garmin_ext.plans")

MAX_EARLY_DAYS = 1
MAX_LATE_DAYS = 1
PARTIAL_SHARE = 0.80
REPLACED_SHARE = 0.80
# Sessions tracked: every role of the plan's own sessions. A B race (a triathlon) is not one the matcher could pair.
UNTRACKED_ROLES = frozenset({"b_race"})
SPORT = "run"  # a session without a sport (every session of a run plan); v4: a session's own "sport" wins
SPORTS = ("run", "bike", "swim")
# v4: a session without a "sport" takes it from its key's slot (plan_sports.session_sport): -bike rides, -swim
# swims; -run, -race, -b and the brick run (-brick) are runs. A triathlon race (sport "tri" or "triathlon") pairs
# with Garmin's multisport activity.
TRI = "tri"
TRI_SPORTS = frozenset({"tri", "triathlon"})
TRI_TYPE_KEYS = frozenset({"multi_sport", "multisport", "triathlon"})
DONE = ("done", "done_early", "done_late")
PARTIAL = ("partial", "partial_early", "partial_late")
SETTLED_POSITIVE = DONE + PARTIAL + ("replaced",)
MOVED = ("done_early", "done_late", "partial_early", "partial_late")
# Offered a same-day run before the other sessions of that day (plan_engine's long, race and quality roles).
FIRST_ROLES = frozenset({"long", "race", "threshold", "intervals", "mp"})
# get_daily_status' pain cap (recent_pain, recent_day_pain): pain at or above this, or sharp pain. The same number
# as log_feedback's progression_hold (plan_tools.HOLD_PAIN) and the weekly review's A6 (plan_review.REVIEW_RULES["pain"]).
PAIN_CAP = 4

_LOCK = threading.Lock()
_STATE: Dict[str, Any] = {}
# The failure a best-effort reader expects: the plan database did not answer. Anything else it catches is
# logged as an ERROR with the place it was raised (status_common.log_soft_failure).
_EXPECTED = (ps.StoreError,)


def _soft(text: str, exc: BaseException, expected: Tuple[type, ...] = _EXPECTED) -> None:
    sc.log_soft_failure(LOG, text, exc, expected)


# --- configuration (plan_tools.register) ----------------------------------------------------------------------


def configure(store_factory: Optional[Callable[[], Optional[ps.PlanStore]]]) -> None:
    """Turn tracking on (a function giving the PlanStore) or off (None). plan_tools.register calls it when
    PLAN_TRACKING=on; the status reports then add the plan through configured_store()."""
    with _LOCK:
        if store_factory is None:
            _STATE.pop("factory", None)
        else:
            _STATE["factory"] = store_factory


def configured_store() -> Optional[ps.PlanStore]:
    """The PlanStore when tracking is on, else None. Never raises."""
    with _LOCK:
        factory: Optional[Callable[[], Optional[ps.PlanStore]]] = _STATE.get("factory")
    if factory is None:
        return None
    try:
        return factory()
    except Exception as exc:  # noqa: BLE001 - tracking is best effort: the factory is the caller's
        _soft("plans: the plan store is not available for tracking", exc)
        return None


def account_fp(store: Optional[ps.PlanStore], profile_id: Any) -> Optional[str]:
    """The account fingerprint for a Garmin profile id, or None (no id, or the database did not answer)."""
    if store is None or profile_id is None or isinstance(profile_id, bool):
        return None
    try:
        return str(store.account_fp(profile_id))
    except Exception as exc:  # noqa: BLE001 - the report goes on without the plan; a bug is logged as an error
        _soft("plans: no account for tracking", exc, (ps.StoreError, ValueError))
        return None
