"""The answer (plan_engine): the plan as JSON, and the plan rules read back on a stored plan (plan_review).

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import hashlib
import json
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import plan_sports
from plan_engine.rules import band_text, DISTANCES, EPS_M, km, MetersPerSecond, pace_text, RULES, shown_km, WEEKDAYS
from plan_engine.sessions import hard_seconds, Paces, Session, session_seconds, Step
from plan_engine.planners import hms, long_run_weekday, rules_for
from plan_engine.inputs import BRace, PlanInputs
from plan_engine.weeks import b_window_side, BWindow, Week
from plan_engine.model import _leaves, easy_share_over, LoadModel
from plan_engine.history import history_session


# --- the answer -----------------------------------------------------------------------------------------------


def step_json(st: Step, paces: Paces) -> Dict[str, Any]:
    if st.kind == "repeat":
        return {"type": "repeat", "times": st.times, "steps": [step_json(c, paces) for c in st.children]}
    out: Dict[str, Any] = {"type": st.kind}
    if st.end == "distance":
        out["distance_m"] = int(round(st.value))
    else:
        out["time_s"] = int(round(st.value))
    band = paces.band(st.band)
    if band is not None:
        out["speed_mps"] = [band[0], band[1]]
        out["pace"] = band_text(band)
    elif st.band:
        out["target"] = st.band
    return out


# a run that is not the A race (release review RL-3): the "mp" band named by the standalone race whose pace it is
LEG_PACE_LABELS = (
    ("marathon", "standalone marathon pace"),
    ("half", "half-marathon pace"),
    ("10k", "10K pace"),
    ("5k", "5K pace"),
)


def leg_pace_label(inputs: PlanInputs) -> str:
    """How the structure text names the "mp" band of a run planner whose race is not the A race: a triathlon's
    run leg or a supporting sport's runs (plan_multi.RunPlanner). The band is the standalone race's pace at that
    distance (Garmin's prediction, by Riegel for another length), not the pace of the race the plan is for (a
    70.3's run off the bike is slower than a standalone half), so it is named by that distance: "standalone
    marathon pace" (1.2.0 live test: a full's taper said "mp", the race's own marathon pace, at the standalone
    marathon's band), "half-marathon pace", "10K pace", "5K pace" (within 1%: a 70.3's 21.1 km leg is the half),
    else "standalone race pace". Before, mp_label called a 70.3's half-marathon band "race pace", about 1 min/km
    faster than the plan's own race_estimate."""
    for name, label in LEG_PACE_LABELS:
        if abs(float(inputs.race_m) - float(DISTANCES[name])) <= 0.01 * float(DISTANCES[name]):
            return label
    return "standalone race pace"


def structure_text(s: Session, paces: Paces) -> str:
    def one(st: Step) -> str:
        if st.kind == "repeat":
            return f"{st.times} x (" + ", ".join(one(c) for c in st.children) + ")"
        # C13: a time step of whole minutes, 10 min or more (a brick run's 45 min), in minutes, not seconds
        size = (
            f"{km(st.value)} km"
            if st.end == "distance" and st.value >= 1000
            else (
                f"{int(st.value)} m"
                if st.end == "distance"
                else f"{int(st.value) // 60} min"
                if st.value >= 600 and int(st.value) % 60 == 0
                else f"{int(st.value)} s"
            )
        )
        band = paces.mp_label if st.band == "mp" else st.band
        what = {"warmup": "warm-up", "cooldown": "cool-down", "recovery": "jog"}.get(st.kind, band or "run")
        pace = band_text(paces.band(st.band))
        return f"{size} {what}" + (f" at {pace}/km" if pace and st.kind != "recovery" else "")

    return ", ".join(one(st) for st in s.steps)


def invariants_answer(inv: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """A plan answer's "invariants" block from the checked invariants: ok, failed, checked, not_enforced and held,
    in that order. Every planner builds it here (1.4.1 review R6: five copies before)."""
    return {
        "ok": all(i["ok"] for i in inv),
        "failed": [i for i in inv if not i["ok"]],
        "checked": [i["id"] for i in inv if not i.get("not_enforced")],
        "not_enforced": [{"id": i["id"], "detail": i["detail"]} for i in inv if i.get("not_enforced")],
        "held": [
            {
                "id": i["id"],
                "days": len(i["held"]),
                "detail": "above the limit with nothing left to cut: " + "; ".join(i["held"][:5]),
            }
            for i in inv
            if i.get("held")
        ],
    }


def note_missing_load(load: Optional["LoadModel"], missing: List[str]) -> None:
    """The planned-load model's gaps in the answer's missing: training_load without a per-minute load (lpm),
    else garmin_load without Garmin's own load to check it against (shared by every planner, review R6)."""
    if load is not None and not load.lpm:
        missing.append("training_load")
    elif load is not None and not load.checks:
        missing.append("garmin_load")


def b_race_json(s: Session) -> Dict[str, Any]:
    """A B race of any sport as the swim, ride and multisport plans show it (its kind as the structure)."""
    return {
        "key": s.key,
        "date": s.date.isoformat(),
        "weekday": WEEKDAYS[s.date.weekday()],
        "role": s.role,
        "km": 0.0,
        "minutes": None,
        "pace": None,
        "hard_or_long": True,
        "structure": s.note,
        "steps": [],
    }


def session_json(s: Session, paces: Paces) -> Dict[str, Any]:
    if s.raw is not None:  # a rebuilt plan's day up to today: as stored
        return copy.deepcopy(s.raw)
    secs = session_seconds(s, paces)
    main = next((st for st in _leaves(s.steps) if st.kind == "interval"), None)
    out = {
        "key": s.key,
        "date": s.date.isoformat(),
        "weekday": WEEKDAYS[s.date.weekday()],
        "role": s.role,
        "km": km(s.distance),
        "minutes": int(round(secs / 60)) if secs is not None and s.role != "b_race" else None,
        "pace": band_text(paces.band(main.band)) if main is not None else None,
        "hard_or_long": s.hard_or_long,
        "structure": structure_text(s, paces) if s.steps else s.note,
        "steps": [step_json(st, paces) for st in s.steps],
    }
    if s.advice:  # only on the sessions that carry one (rule 7's notes), so other plans keep their bytes
        out["note"] = s.advice
    if s.sport != "run":  # v4: only on the sessions of another sport, so run plans keep their bytes
        out["sport"] = s.sport
    return out


def week_json(w: Week, paces: Paces) -> Dict[str, Any]:
    if w.raw is not None:  # a rebuilt plan's week that ended by today: as stored
        return copy.deepcopy(w.raw)
    longs = [s.distance for s in w.sessions if s.role == "long"]
    return {
        "week": w.number,
        "start": w.start.isoformat(),
        "end": w.end.isoformat(),
        "phase": w.phase,
        "kind": w.kind,
        "target_km": km(w.target),
        "planned_km": shown_km(s for s in w.sessions if s.counts),
        "long_km": km(max(longs)) if longs else None,
        "sessions": [session_json(s, paces) for s in w.sessions],
    }


# --- the plan rules on a stored plan (plan_review) ---------------------------------------------------------------
#
# plan_review patches a stored plan (its session JSON; no Week objects) and checks the patch against the three plan
# rules a shortening can break: the long-session step (rule 3), the shortest session and 80% easy. These are the
# planners' own checks on that JSON: the same step chain as the invariants (long_step_chain: the reference is the
# last normal week's long session that counts, rule 7's holds around a B race and the last late_long_days before
# the race left out, no step after a gap week, a reduced week's long session at most the peak one), the same hard
# seconds (hard_seconds on the stored steps, plan_bike.quality_seconds, plan_swim.week_hard_m) and the same limits,
# so the review and the engine cannot read one plan differently (review 1.2.4: the review's own copies refused or
# cut what the engine allows on 6 of the 19 golden plans). Each problem is keyed by its week's start (a short
# session by its date), so a patch is checked week by week.


@dataclasses.dataclass(frozen=True)
class LongWeek:
    """One week of a stored plan for rule 3's long-session step, in the sport's unit: its start (ISO), kind, its
    longest long session (None without one); counts: that session is a step reference (late_long_days or more
    before the race, and rule 7 does not hold it); peak: it may be the peak one (late_long_days or more before the
    race); gap: rule 3's gap week (the next normal week's long session gets no step)."""

    start: str
    kind: str
    long: Optional[float]
    counts: bool = False
    peak: bool = False
    gap: bool = False


def long_step_chain(
    weeks: Sequence[LongWeek], step: float, start: Optional[float], eps: float, floor: float = 0.0
) -> Tuple[Dict[str, Tuple[float, float]], Dict[str, float]]:
    """Rule 3's long-session step over a plan's weeks, as the invariants check it: a normal week's long session at
    most the reference + `step` (+ 0 after a gap week), the reference the last normal week's long session that
    counts (at least `floor`; from `start`, or unknown until the first such session when None), and a reduced
    week's long session at most the peak one. (problems {week start: (long, limit)}, limits {normal week start: the
    most its long session may be, where the reference is known})."""
    problems: Dict[str, Tuple[float, float]] = {}
    limits: Dict[str, float] = {}
    ref = start
    peak = 0.0
    gap = False
    for w in weeks:
        if w.kind == "week0":
            continue
        if w.kind == "normal":
            if ref is not None:
                limit = max(ref, floor) + (0.0 if gap else step)
                limits[w.start] = limit
                if w.long is not None and w.long > limit + eps:
                    problems[w.start] = (w.long, limit)
            if w.long is not None and w.counts:
                ref = w.long
            if w.long is not None and w.peak:
                peak = max(peak, w.long)
        elif w.long is not None and peak > 0 and w.long > peak + eps:
            problems[w.start] = (w.long, peak)
        if w.long is not None and w.kind == "normal":
            gap = False
        elif w.long is None and w.gap:
            gap = True
    return problems, limits


def b_windows_of_answer(items: Any) -> List[BWindow]:
    """The B windows of a plan answer's "b_races" (b_races_answer: each planned-around B race, its mini-taper and
    recovery days); an item that is not one is left out."""

    def days(pair: Any) -> Tuple[dt.date, ...]:
        if not isinstance(pair, list) or len(pair) != 2:
            return ()
        first, last = dt.date.fromisoformat(str(pair[0])), dt.date.fromisoformat(str(pair[1]))
        return tuple(first + dt.timedelta(days=i) for i in range((last - first).days + 1))

    out: List[BWindow] = []
    for b in items if isinstance(items, list) else []:
        try:
            out.append(
                BWindow(
                    BRace(dt.date.fromisoformat(str(b["date"])), str(b["kind"])),
                    days(b.get("mini_taper")),
                    days(b.get("recovery")),
                )
            )
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return out


def stored_sessions(week: Mapping[str, Any], sport: str) -> List[Dict[str, Any]]:
    """A stored week's sessions of `sport` (its "sport", else run), the races left out."""
    return [
        s
        for s in week.get("sessions") or []
        if isinstance(s, dict)
        and s.get("role") not in ("race", "b_race")
        and plan_sports.session_sport(s, by_slot=False) == sport
    ]


def stored_weeks(plan: Mapping[str, Any]) -> List[Dict[str, Any]]:
    weeks = plan.get("weeks")
    return [w for w in weeks if isinstance(w, dict)] if isinstance(weeks, list) else []


def stored_race_day(plan: Mapping[str, Any]) -> Optional[dt.date]:
    """The A race's day of a stored plan (a fitness plan: its last day), None when it has none."""
    for raw in (
        (plan.get("race") or {}).get("date") if isinstance(plan.get("race"), dict) else None,
        (plan.get("fitness") or {}).get("end_date") if isinstance(plan.get("fitness"), dict) else None,
    ):
        if raw:
            try:
                return dt.date.fromisoformat(str(raw))
            except ValueError:
                continue
    return None


def stored_steps(raw: Any, band_of: Callable[[Mapping[str, Any]], Optional[str]]) -> Tuple[Step, ...]:
    """The Step tuple of a stored session's "steps" (step_json's inverse: a repeat with its children, a distance or
    a timed step); band_of names each leaf's band."""
    out: List[Step] = []
    for st in raw if isinstance(raw, list) else []:
        if not isinstance(st, dict):
            continue
        if st.get("type") == "repeat":
            out.append(Step("repeat", times=int(st.get("times") or 1), children=stored_steps(st.get("steps"), band_of)))
        elif "time_s" in st:
            out.append(Step(str(st.get("type")), "time", float(st.get("time_s") or 0.0), band_of(st)))
        else:
            out.append(Step(str(st.get("type")), "distance", float(st.get("distance_m") or 0.0), band_of(st)))
    return tuple(out)


class _StoredStepPaces(Paces):
    """The pace bands a stored plan's run steps carry (step_json wrote each as Paces.band gave it), by the band
    name history_session gives the step: hard_seconds then times each step as the plan did. No LT speed when the
    week is counted in metres (a plan built without one, or a week with a step whose pace the plan does not
    store)."""

    def __init__(self, bands: Mapping[str, Tuple[float, float]], timed: bool, rules: Mapping[str, Any]) -> None:
        super().__init__(MetersPerSecond(1.0) if timed else None, None, rules)
        self._stored = dict(bands)

    def raw_band(self, name: Optional[str]) -> Optional[Tuple[float, float]]:
        if name is None or self.lt is None:
            return None
        return self._stored.get(name)


def _stored_bands(raw: Any, steps: Sequence[Step], out: Dict[str, Tuple[float, float]]) -> None:
    """The speeds of each band among a stored session's steps (`raw`) read as `steps` (history_session)."""
    entries = [r for r in raw if isinstance(r, Mapping)] if isinstance(raw, list) else []
    for st, r in zip(steps, entries):
        if st.kind == "repeat":
            _stored_bands(r.get("steps"), st.children, out)
            continue
        speed = r.get("speed_mps")
        if st.band and isinstance(speed, list) and len(speed) == 2:
            out.setdefault(st.band, (float(speed[0]), float(speed[1])))


def stored_run_hard(
    runs: Sequence[Mapping[str, Any]],
    plan_bands: Mapping[str, Tuple[float, float]],
    timed: bool,
    rules: Mapping[str, Any],
) -> Tuple[float, float]:
    """(quality, all) of a stored week's runs by hard_seconds, each run read by history_session (its steps' bands,
    as a rebuild reads a stored week) and timed at the speeds its own steps carry (a band it has no step of, at the
    plan's: `plan_bands`). A work step whose pace the plan does not store (race-pace work without a marathon pace:
    the planner timed it at its race estimate, which the stored plan does not carry) leaves the week in metres."""
    sessions: List[Tuple[Session, Dict[str, Tuple[float, float]]]] = []
    for raw in runs:
        s = history_session(raw)
        if s is None or not s.counts:
            continue
        own: Dict[str, Tuple[float, float]] = {}
        _stored_bands(raw.get("steps"), s.steps, own)
        sessions.append((s, own))
    timed = timed and all(
        st.end == "time" or st.band is None or st.band in {**plan_bands, **own}
        for s, own in sessions
        for st in _leaves(s.steps)
    )
    hard = total = 0.0
    for s, own in sessions:
        h, t = hard_seconds(s, _StoredStepPaces({**plan_bands, **own}, timed, rules))
        hard, total = hard + h, total + t
    return hard, total


def _stored_gap(w: Mapping[str, Any], runs: Sequence[Mapping[str, Any]], inputs: Optional[PlanInputs]) -> bool:
    """long_gap on a stored week: a normal or deload week without a long run that has no run, or a blocked run
    day (the calendar's long run standing in is not in the stored plan: the week counts as a gap then too)."""
    if w.get("kind") not in ("normal", "deload") or any(s.get("role") == "long" for s in runs):
        return False
    if not runs:
        return True
    if inputs is None:
        return False
    run_days = set(inputs.run_days) - set(inputs.rest_days)
    start = dt.date.fromisoformat(str(w.get("start")))
    return any(
        start + dt.timedelta(days=i) in inputs.blocked_dates and (start + dt.timedelta(days=i)).weekday() in run_days
        for i in range(7)
    )


def stored_run_steps(
    plan: Mapping[str, Any], inputs: Optional[PlanInputs]
) -> Tuple[Dict[str, Tuple[float, float]], Dict[str, float]]:
    """Rule 3's long-run step on a stored plan's runs (long_step_chain in metres, from the longest run of the last
    8 weeks, never under the easy minimum; rule 7's holds from the answer's "b_races"): (problems, limits) by week
    start. `inputs` (the stored echo's) give the distance's rules, the long-run day and the blocked days (None:
    the general rules)."""
    rules = rules_for(RULES, inputs) if inputs is not None else RULES
    long_wd = long_run_weekday(inputs) if inputs is not None else 6
    race_day = stored_race_day(plan)
    windows = b_windows_of_answer(plan.get("b_races"))
    late = int(rules["late_long_days"])
    chain: List[LongWeek] = []
    for w in stored_weeks(plan):
        runs = stored_sessions(w, "run")
        longs = [s for s in runs if s.get("role") == "long"]
        lmax = max((float(s.get("km") or 0.0) * 1000.0 for s in longs), default=None)
        counts = peak = False
        if longs:
            day = dt.date.fromisoformat(str(longs[0].get("date")))
            peak = race_day is None or (race_day - day).days >= late
            counts = peak and all(b_window_side(rules, bw, day, long_wd) is None for bw in windows)
        chain.append(
            LongWeek(str(w.get("start")), str(w.get("kind")), lmax, counts, peak, _stored_gap(w, runs, inputs))
        )
    raw = plan.get("start")
    longest = raw.get("longest_run_8w_km") if isinstance(raw, dict) else None
    first = (
        max(float(longest) * 1000.0, float(rules["easy_min_km"]) * 1000.0)
        if isinstance(longest, (int, float)) and not isinstance(longest, bool)
        else None
    )
    return long_step_chain(chain, float(rules["long_step_m"]), first, EPS_M)


def stored_run_problems(plan: Mapping[str, Any], inputs: Optional[PlanInputs]) -> Dict[str, Dict[str, str]]:
    """Rules 3, 4 and 9 on a stored plan's runs, as _invariant_problems checks them: long_step (stored_run_steps),
    easy_min_km (a long run under the easy minimum: the part of long_cap a shortening can break) and easy_share
    (hard_seconds of each week's runs). {rule: {week start, or a long run's date: detail}}."""
    rules = rules_for(RULES, inputs) if inputs is not None else RULES
    easy_min = float(rules["easy_min_km"]) * 1000.0
    weeks = stored_weeks(plan)
    plan_bands: Dict[str, Tuple[float, float]] = {}
    for w in weeks:
        for raw in stored_sessions(w, "run"):
            read = history_session(raw)
            if read is not None:
                _stored_bands(raw.get("steps"), read.steps, plan_bands)
    out: Dict[str, Dict[str, str]] = {"long_step": {}, "easy_min_km": {}, "easy_share": {}}
    for w in weeks:
        if w.get("kind") == "week0":
            continue
        runs = stored_sessions(w, "run")
        for s in runs:
            if s.get("role") == "long" and float(s.get("km") or 0.0) * 1000.0 < easy_min - EPS_M:
                out["easy_min_km"][str(s.get("date"))] = f"{s.get('date')}: long run {s.get('km')} km"
        hard, total = stored_run_hard(runs, plan_bands, bool(plan_bands), rules)
        if easy_share_over(hard, total, float(rules["easy_share_min"])):
            out["easy_share"][str(w.get("start"))] = (
                f"week of {w.get('start')}: {round(100 * (1 - hard / total))}% easy"
            )
    for start, (long, limit) in stored_run_steps(plan, inputs)[0].items():
        out["long_step"][start] = f"week of {start}: long {km(long)} km > {km(limit)} km"
    return out


def content_hash(rules_version: int, inputs: Mapping[str, Any], weeks: Any) -> str:
    text = json.dumps(
        {"rules_version": rules_version, "inputs": inputs, "weeks": weeks},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def summary(weeks: Sequence[Week]) -> Dict[str, Optional[float]]:
    real = [w for w in weeks if w.kind != "week0"]
    longs = [s.distance for w in real for s in w.sessions if s.role == "long"]
    return {
        "peak_km": max((shown_km(s for s in w.sessions if s.counts) for w in real), default=0.0),  # rule 8
        "peak_long_km": km(max(longs)) if longs else None,
        "weeks": float(len(real)),
    }


def race_block(inputs: PlanInputs, paces: Optional[Paces] = None) -> Dict[str, Any]:
    """The answer's "race": its date, distance and goal, and in a plan the race pace: marathon_pace (its v3 name)
    for the marathon and the half, race_pace for every other distance (app test 8b: a 5K, 10K or custom race
    answered marathon_pace too, beside race_pace). v4: a custom distance adds distance_km."""
    out: Dict[str, Any] = {"date": inputs.race_date.isoformat(), "distance": inputs.race_distance}
    if inputs.race_distance == "custom":
        out["distance_km"] = round(float(inputs.race_m) / 1000.0, 3)
    out["goal_time"] = hms(inputs.goal_time_s) if inputs.goal_time_s else None
    if paces is not None:
        pace = pace_text(paces.mp) if paces.mp else None
        out["marathon_pace" if inputs.race_distance in ("marathon", "half") else "race_pace"] = pace
    return out
