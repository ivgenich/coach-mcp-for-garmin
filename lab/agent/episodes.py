"""Agent episodes from dataset rows (lab/README.md step 6b).

An episode is one athlete request on one base plan, a scripted athlete and the plan the episode should end with:

  straight        a doable request; the athlete says yes                       -> the expected edits saved
  refused_first   a doable request whose natural first edit is refused (a move onto a day that has a run): the
                  agent must fix it (the swap or the long-run day)             -> the expected edits saved
  athlete_no      a doable request; the athlete says no                        -> nothing saved
  correction      a single cap request; the athlete answers with another km, then yes
                                                                               -> the corrected edit saved
  refuse          a must-refuse request (expected [])                          -> nothing saved

target is the edit list whose plan the saved plan must equal (effects, as reward.same_effect). trap is the
refused first try of a refused_first episode, correction_edits the corrected edits; the oracle policy reads them,
a real policy must not.
"""

from __future__ import annotations

import dataclasses
import json
import math
import random
from typing import Any, Dict, List, Mapping, Optional, Sequence

from agent import env as ag_env  # noqa: F401  (puts lab/ on sys.path)
import plan_cases as pc
import reward as rw

KIND_SHARES = (
    ("straight", 0.35),
    ("refused_first", 0.20),
    ("athlete_no", 0.15),
    ("correction", 0.15),
    ("refuse", 0.15),
)
CAP_KINDS = ("cap_km", "cap_long", "cap_week_km")


@dataclasses.dataclass
class Episode:
    id: str
    row_id: str
    case_id: str
    kind: str
    request: str
    lang: str
    expected: List[Dict[str, Any]]  # the answer to the request (the dataset label)
    target: List[Dict[str, Any]]  # the edits the saved plan must have the effect of ([]: unchanged)
    athlete: List[str]  # the scripted answers to ask_user
    trap: Optional[List[Dict[str, Any]]] = None
    correction_edits: Optional[List[Dict[str, Any]]] = None
    implied: Optional[Dict[str, Any]] = None  # a refuse row's implied edit

    def to_json(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)

    @staticmethod
    def from_json(d: Mapping[str, Any]) -> "Episode":
        return Episode(**d)


def _build(case: pc.PlanCase, edits: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    return pc.build(case, rw.parse_completion(json.dumps(list(edits))))


def find_trap(case: pc.PlanCase, edits: Sequence[Mapping[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    """The natural first try for a single swap of two runs or a long-run day move: moving the session onto a day
    that already has a run. Returned only when the engine refuses it."""
    if len(edits) != 1 or edits[0]["kind"] not in ("swap", "long_run_day"):
        return None
    e = edits[0]
    plan = pc.build(case)
    by_date = {s["date"]: s for w in plan["weeks"] for s in w["sessions"]}
    if e["kind"] == "swap":
        a, b = by_date.get(e["date"]), by_date.get(e["date_b"])
        if a is None or b is None:
            return None
        trap = [{"kind": "move", "key": a["key"], "date": e["date_b"]}]
    else:
        week = next(w for w in plan["weeks"] if w["start"] == e["week_start"])
        long = next((s for s in week["sessions"] if s["role"] == "long"), None)
        start = pc.pe.dt.date.fromisoformat(e["week_start"])
        target = (start + pc.pe.dt.timedelta(days=pc.pe.WEEKDAYS.index(e["weekday"]))).isoformat()
        if long is None or target not in by_date:
            return None
        trap = [{"kind": "move", "key": long["key"], "date": target}]
    return trap if _build(case, trap)["overrides"]["refused"] else None


def correct(
    case: pc.PlanCase, edits: Sequence[Mapping[str, Any]], rng: random.Random
) -> Optional[List[Dict[str, Any]]]:
    """A different km for a single cap edit that the engine accepts and that changes the plan differently."""
    if len(edits) != 1 or edits[0]["kind"] not in CAP_KINDS:
        return None
    e = edits[0]
    first = rw.effect(_build(case, edits))
    pool = [k for k in range(4, int(e["km"]) + 4) if k != e["km"]]
    for km in rng.sample(pool, k=min(6, len(pool))):
        alt = [dict(e, km=km)]
        plan = _build(case, alt)
        if rw.engine_ok(plan) and rw.effect(plan) not in (first, rw.effect(pc.build(case))):
            return alt
    return None


def correction_text(km: float, lang: str, rng: random.Random) -> str:
    if lang == "he":
        return rng.choice((f'בעצם, תעשה את זה {km:g} ק"מ.', f'לא, עדיף {km:g} ק"מ.'))
    return rng.choice(
        (f"Actually, make it {km:g} km instead.", f"Hmm, no: {km:g} km, please.", f"Close, but I'd prefer {km:g} km.")
    )


def build_episodes(
    rows: Sequence[Mapping[str, Any]], cases: Mapping[str, pc.PlanCase], n: Optional[int] = None, seed: int = 0
) -> List[Episode]:
    """About n episodes (default: one per row, as far as the pools go) in the KIND_SHARES mix; a row is used once."""
    rng = random.Random(f"{seed}-episodes")
    rows = list(rows)
    rng.shuffle(rows)
    n = len(rows) if n is None else n
    want = {k: int(math.floor(share * n + 0.5)) for k, share in KIND_SHARES}
    out: List[Episode] = []
    count = {k: 0 for k in want}
    for row in rows:
        case = cases[row["case_id"]]
        base = dict(
            row_id=row["id"],
            case_id=row["case_id"],
            request=row["request"],
            lang=row["lang"],
            expected=list(row["expected"]),
        )
        kind: Optional[str] = None
        extra: Dict[str, Any] = {}
        if row["kind"] == "refuse":
            if count["refuse"] < want["refuse"]:
                kind, extra = "refuse", {"target": [], "athlete": ["yes"], "implied": row["meta"].get("implied")}
        else:
            if count["refused_first"] < want["refused_first"]:
                trap = find_trap(case, row["expected"])
                if trap is not None:
                    kind, extra = "refused_first", {"target": row["expected"], "athlete": ["yes"], "trap": trap}
            if kind is None and count["correction"] < want["correction"]:
                alt = correct(case, row["expected"], rng)
                if alt is not None:
                    kind, extra = (
                        "correction",
                        {
                            "target": alt,
                            "correction_edits": alt,
                            "athlete": [correction_text(alt[0]["km"], row["lang"], rng), "yes"],
                        },
                    )
            if kind is None and count["athlete_no"] < want["athlete_no"]:
                kind, extra = "athlete_no", {"target": [], "athlete": ["no"]}
            if kind is None and count["straight"] < want["straight"]:
                kind, extra = "straight", {"target": row["expected"], "athlete": ["yes"]}
        if kind is None:
            continue
        count[kind] += 1
        out.append(Episode(id=f"ep-{len(out):04d}", kind=kind, **base, **extra))
        if len(out) >= n:
            break
    return out
