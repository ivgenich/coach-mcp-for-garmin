"""The sports a training plan knows: a small registry (SportSpec), pure and standard library only.

Release 1.2.0 (plan rules v4) builds plans for running at any distance and, step by step, for a bike event, a
swim and a triathlon. This module holds what every planner and the session keys share about a sport:

- unit: what its weekly volume and long session are counted in, "m" (metres: run, swim) or "s" (seconds: bike);
- slot: the session-key slot of its sessions ("YYYYMMDD-<slot>", plan_engine.session_key); the A race ("race"),
  a B race ("b") and the run off the bike in a brick ("brick") have their own slots;
- group: the hard-day spacing group. Hard or long sessions of one group count against each other (run and bike
  are both "land": legs), a swim only against other swims ("water").

Run plans read only the run entry and the slots. Later steps add their sports' rules here ("by_sport").
"""

from __future__ import annotations

import dataclasses
from typing import Dict, Optional, Tuple


@dataclasses.dataclass(frozen=True)
class SportSpec:
    sport: str
    unit: str    # "m" or "s"
    slot: str    # its session-key slot
    group: str   # hard-day spacing group: "land" (run, bike) or "water" (swim)


SPORTS: Dict[str, SportSpec] = {
    "run": SportSpec("run", "m", "run", "land"),
    "bike": SportSpec("bike", "s", "bike", "land"),
    "swim": SportSpec("swim", "m", "swim", "water"),
}

# Every session-key slot, in this order (plan_store.SESSION_KEY_RE matches exactly these): a run, the A race, a
# B race, a ride, a swim, and the run of a brick (after the ride, the same day).
SESSION_SLOTS: Tuple[str, ...] = ("run", "race", "b", "bike", "swim", "brick")

# The sport a slot's sessions are; None: a race slot, whose sport is the race's own.
SLOT_SPORT: Dict[str, Optional[str]] = {"run": "run", "race": None, "b": None, "bike": "bike", "swim": "swim",
                                        "brick": "run"}


def spec(sport: str) -> SportSpec:
    """The SportSpec of `sport`; ValueError for a sport the plans do not know."""
    found = SPORTS.get(sport)
    if found is None:
        raise ValueError("plan_sports: unknown sport")
    return found


def slot_of(sport: str) -> str:
    """The session-key slot of a planned session of `sport`."""
    return spec(sport).slot


def sport_of_slot(slot: str) -> Optional[str]:
    """The sport of a session-key slot (None for the race slots); ValueError for an unknown slot."""
    if slot not in SLOT_SPORT:
        raise ValueError("plan_sports: unknown session slot")
    return SLOT_SPORT[slot]


def spaced_together(a: str, b: str) -> bool:
    """True when hard or long sessions of sports `a` and `b` count against each other for the hard-day
    spacing (the same group)."""
    return spec(a).group == spec(b).group
