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
from typing import Any, Dict, Mapping, Optional, Tuple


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


def key_slot(key: str) -> str:
    """The slot of a session key or a retired row's key ("20261206-bike~0123abcd" -> "bike"); "" for any other
    text. Not checked against SESSION_SLOTS: an unknown slot reads as a run in session_sport."""
    return key[9:].split("~", 1)[0] if len(key) > 9 and key[8] == "-" else ""


def session_sport(session: Mapping[str, Any], slot: Optional[str] = None, *, by_slot: bool = True) -> str:
    """A stored plan session's sport, the one helper the tracking, the writes and the weekly review share.

    Its own "sport" (written only when it is not a run) when that is non-empty text, as stored (a tri race's
    "tri" too; callers narrow it to the sports they handle). Else, with `by_slot`, the sport of its key's slot
    (`slot`, default key_slot of its "key"; a race slot, the brick's or an unknown one: run), else run."""
    sport = session.get("sport")
    if isinstance(sport, str) and sport:
        return sport
    if not by_slot:
        return "run"
    if slot is None:
        slot = key_slot(str(session.get("key") or ""))
    return SLOT_SPORT.get(slot) or "run"


# The sport each B race kind (plan_engine.B_RACE_KINDS) is raced in, "tri" for a triathlon. A stored B race session
# (role b_race, slot "b") carries no "sport": the engine stores its kind in "structure".
B_RACE_KIND_SPORT: Dict[str, str] = {"run": "run", "bike": "bike", "swim": "swim", "tri_full": "tri",
                                     "tri_half": "tri", "tri_olympic": "tri", "tri_sprint": "tri"}


def b_race_sport(session: Mapping[str, Any]) -> str:
    """A stored B race session's sport: its own "sport" when it is non-empty text, else its kind's (its
    "structure", B_RACE_KIND_SPORT): run, bike, swim, or tri for a triathlon. An unknown or missing kind reads as
    a run, as the B race slot does in session_sport."""
    sport = session.get("sport")
    if isinstance(sport, str) and sport:
        return sport
    return B_RACE_KIND_SPORT.get(str(session.get("structure") or ""), "run")
