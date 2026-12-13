"""The plan-wide invariants of a multisport plan: multi_invariants."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Sequence, Set, Tuple

import plan_bike as pb
import plan_engine as pe
import plan_sports
import plan_tri

from plan_multi.rules import SPORT_ORDER
from plan_multi.cap import MultiPlan
from plan_multi.weeks import _long_pairs, _swim_shared
from plan_multi.checks import hard_days_in_a_row


def multi_invariants(mp: MultiPlan, merged: Sequence[pe.Week]) -> List[Dict[str, Any]]:
    """Every rule of a multisport plan, recomputed from the sessions: each sport's own loop ("<sport>.<id>"),
    then the plan-wide ones."""
    out: List[Dict[str, Any]] = []
    for sport in SPORT_ORDER:
        if sport in mp.planners:
            out += mp.planners[sport].invariants()

    def add(rule: str, problems: List[str]) -> None:
        out.append({"id": rule, "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems})

    i = mp.inputs
    sessions = [s for w in merged for s in w.sessions if not s.history]
    planned = [s for s in sessions if s.role not in ("race", "b_race")]
    cal: Dict[dt.date, List[pe.FixedSession]] = {}
    for f in mp.snap.fixed:
        if not f.own:
            cal.setdefault(f.date, []).append(f)
    b_tri: Set[dt.date] = set()
    for bw in mp.windows:  # 1.2: a B race counts as a hard calendar session of its day (a triathlon: a brick)
        b = bw.race
        tri = b.kind not in plan_sports.SPORTS
        cal.setdefault(b.date, []).append(pe.FixedSession(b.date, "bike" if tri else b.kind, True))
        if tri:
            b_tri.add(b.date)
    per_sport: Dict[Tuple[dt.date, str], int] = {}
    keys: Dict[str, int] = {}
    for s in sessions:
        keys[s.key] = keys.get(s.key, 0) + 1
    for s in planned:
        sport = s.sport
        per_sport[(s.date, sport)] = per_sport.get((s.date, sport), 0) + 1
    add(
        "one_session_per_sport_per_day",
        [f"{d.isoformat()}: {n} {sp} sessions" for (d, sp), n in sorted(per_sport.items()) if n > 1]
        + [f"key {k}: {n} sessions" for k, n in sorted(keys.items()) if n > 1],
    )
    days = sorted({s.date for s in planned})
    count = {d: sum(1 for s in planned if s.date == d) + len(cal.get(d, ())) for d in days}
    add("max_sessions_per_day", [f"{d.isoformat()}: {n} sessions" for d, n in count.items() if n > 2])
    bricks = {s.date for s in planned if s.key.endswith("-brick")}
    hard_days: Dict[dt.date, int] = {}
    for s in planned:
        if s.hard_or_long:
            hard_days[s.date] = hard_days.get(s.date, 0) + 1
    one_hard = []
    for d, n in sorted(hard_days.items()):
        n += sum(1 for f in cal.get(d, ()) if f.hard or f.long)
        if n > 1 and not (n == 2 and _swim_shared(planned, d, bricks)):
            one_hard.append(f"{d.isoformat()}: {n} hard sessions")
    add("one_hard_per_day", one_hard)
    shape: List[str] = []
    for w in merged:
        cap = plan_tri.brick_cap(w.phase, mp.preset) if mp.preset is not None and w.kind == "normal" else 0
        items = [
            (s.date, s.key.split("-", 1)[1], (pb.ride_seconds(s) / 60.0 if s.key.endswith("-brick") else 0.0))
            for s in w.sessions
            if s.role not in ("race", "b_race")
        ]
        shape += plan_tri.brick_problems(items, float(cap))
    add("brick_shape", shape)
    runs: Dict[dt.date, int] = {}
    for s in planned:
        if s.sport == "run":
            runs[s.date] = runs.get(s.date, 0) + 1
    add("one_run_per_day", [f"{d.isoformat()}: {n} runs" for d, n in sorted(runs.items()) if n > 1])
    add(
        "slot_matches_sport",
        [
            f"{s.key}: {pe.a_an(s.sport)} session in the {s.key.split('-', 1)[1]} slot"
            for s in sessions
            if plan_sports.sport_of_slot(s.key.split("-", 1)[1]) not in (None, s.sport)
        ],
    )
    # D5 and the brick rule, with the calendar's hard sessions and the race
    land: Set[dt.date] = set()
    water: Set[dt.date] = set()
    any_hard: Set[dt.date] = set()
    mine: Set[dt.date] = set()
    for s in planned:
        if s.hard_or_long:
            mine.add(s.date)
            any_hard.add(s.date)
            (water if s.sport == "swim" else land).add(s.date)
    land |= bricks
    any_hard |= bricks
    mine |= bricks
    for d, fs in cal.items():
        for f in fs:
            if f.hard or f.long:
                any_hard.add(d)
                if f.sport == "swim":
                    water.add(d)
                elif f.sport in ("run", "bike"):
                    land.add(d)
    race_land = i.sport != "swim"
    (land if race_land else water).add(i.race_date)
    any_hard.add(i.race_date)
    if i.sport == "tri":
        bricks = bricks | {i.race_date}
    bricks = bricks | b_tri
    adj: List[str] = []
    one = dt.timedelta(days=1)
    pairs = _long_pairs(i, planned, cal)
    for group, name in ((land, "hard run or bike days"), (water, "hard swims")):
        for d in sorted(group):
            if d + one in group and (d in mine or d + one in mine) and (d, d + one) not in pairs:
                adj.append(f"{d.isoformat()} and {(d + one).isoformat()}: {name} adjacent")
    for d in sorted(bricks):
        for near in (d - one, d + one):
            if near in any_hard and (near in mine or d in mine) and (min(d, near), max(d, near)) not in pairs:
                first, second = (d, near) if d < near else (near, d)
                adj.append(f"{first.isoformat()} and {second.isoformat()}: a hard session next to a brick")
    add("no_adjacent_hard", sorted(set(adj)))
    out.append(hard_days_in_a_row(mp, merged))
    add(
        "rest_days",
        [
            f"{s.date.isoformat()}: a session on a rest day or blocked date"
            for s in planned
            if s.date.weekday() in i.rest_days or s.date in i.blocked_dates
        ],
    )
    if mp.windows:  # 1.2: checked when the plan has B races (a plan without keeps its list)
        add(
            "b_race_day",
            [
                f"{s.date.isoformat()}: {pe.a_an(s.sport)} session on the day of {pe.a_an(bw.race.kind)} B race"
                for bw in mp.windows
                for s in planned
                if s.date == bw.race.date and pe.b_race_blocks(bw.race.kind, s.sport)
            ],
        )
    model = mp.model
    if model is None or not model.enforced:
        out.append(
            {
                "id": "acwr_cap",
                "ok": True,
                "not_enforced": True,
                "detail": f"not enforced: {model.reason if model is not None else None}",
            }
        )
    else:
        limit = float(mp.rules["acwr"]["max"])
        held = {d for d, _r in mp.held}
        bad = [
            f"{d.isoformat()}: ratio {round(r, 2)}"
            for d, r in mp.ratios()
            if r > limit + 1e-9 and d not in held and mp.planned_near(d)
        ]  # F8: the others acwr_unplanned
        add("acwr_cap", bad)
        if mp.held:
            out[-1]["held"] = [f"{d.isoformat()}: ratio {round(r, 2)}" for d, r in mp.held]
    # D-cal (1.2.0 app test 1.5): a long calendar session of a sport is the week's long session of it (classified
    # long; the size rule is each planner's)
    add("calendar_counted", pe.calendar_counted_problems([w for w in merged if w.kind != "week0"], mp.snap.fixed))
    return out
