"""The review's inputs: feedback, runs, health, the stored plan's sessions of every sport, the stored weeks and
paces, and the change ids."""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

import plan_engine as pe
import plan_sports

from plan_review.rules import (
    DONE,
    Km,
    PARTIAL,
    REVIEW_RULES,
    REVIEW_RULES_VERSION,
    SPORT_FIELD,
    SPORT_ORDER,
    SPORT_UNITS,
)


# --- inputs -----------------------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Feedback:
    rpe: int
    pain: int
    sharp: bool


@dataclasses.dataclass(frozen=True)
class Run:
    """A linked activity: its distance and average speed (None when Garmin did not give them)."""

    km: Optional[Km]
    speed_mps: Optional[pe.MetersPerSecond]
    # v4 step E: the activity's sport group (run, bike, swim, other; None: not read), its minutes (Garmin's
    # duration, as tracking reads it), its moving seconds and its average power (W); None when not given
    sport: Optional[str] = None
    minutes: Optional[float] = None
    moving_s: Optional[float] = None
    power_w: Optional[float] = None


@dataclasses.dataclass(frozen=True)
class Health:
    """The week's health numbers. flags: weekly_status.evaluate_flags ids; today_level: daily_status' level
    today (None when not read); today_caps (v2): the kinds of daily_status' caps today (each item's "cap": rest,
    no_hard, shorten; empty when none or not read). red_flag (1.4.6): a red flag was logged today, so A8 proposes nothing:
    an easy session is a go-ahead too, and the day's answer is the doctor's check."""

    flags: Tuple[str, ...] = ()
    hrv_7d: Optional[float] = None
    hrv_28d: Optional[float] = None
    short_nights: Optional[int] = None
    acwr: Optional[float] = None
    today_level: Optional[str] = None
    today_caps: Tuple[str, ...] = ()
    red_flag: bool = False


def a8_cap(health: Health, rules: Mapping[str, Any] = REVIEW_RULES) -> Optional[str]:
    """The strictest of today's daily caps that A8 reads (rules["daily_caps"]: rest, then no_hard), or None. A
    shorten cap is not one: A8 keeps a session's length, which is not shortening. None on a red-flag day."""
    if health.red_flag:
        return None
    return next((c for c in rules.get("daily_caps") or () if c in health.today_caps), None)


@dataclasses.dataclass(frozen=True)
class Session:
    key: str
    date: dt.date
    role: str
    km: Km
    minutes: Optional[float]


def sessions_of(body: Any) -> List[Session]:
    """The stored plan body's run sessions (not the races, v4: nor the rides and swims), by date."""
    out = []
    weeks = body.get("weeks") if isinstance(body, dict) else None
    for w in weeks if isinstance(weeks, list) else []:
        for s in (w.get("sessions") or []) if isinstance(w, dict) else []:
            if not isinstance(s, dict) or s.get("role") in ("race", "b_race") or not isinstance(s.get("role"), str):
                continue
            if session_sport(s) != "run":
                continue
            try:
                day = dt.date.fromisoformat(str(s.get("date")))
                km = float(s.get("km") or 0.0)
            except (TypeError, ValueError):
                continue
            minutes = s.get("minutes")
            out.append(
                Session(
                    str(s.get("key")),
                    day,
                    str(s["role"]),
                    Km(km),
                    float(minutes) if isinstance(minutes, (int, float)) and not isinstance(minutes, bool) else None,
                )
            )
    return sorted(out, key=lambda x: (x.date, x.key))


def _in_week(sessions: Iterable[Session], start: dt.date) -> List[Session]:
    end = start + dt.timedelta(days=6)
    return [s for s in sessions if start <= s.date <= end]


def _km(values: Iterable[float]) -> Km:
    return Km(round(sum(values), 1))


def _mean(values: Sequence[int]) -> Optional[float]:
    return round(sum(values) / len(values), 1) if values else None


def change_id(
    plan_id: str,
    week_start: dt.date,
    rule: str,
    kind: str,
    sport: Optional[str] = None,
    day: Optional[dt.date] = None,
) -> str:
    """A change's stable id; a ride's or a swim's change (v4) names its sport, a run's keeps the id it had. An A8
    change names its day too (v2): one reviewed week can hold A8 swaps of different days, and each needs an id of
    its own (an approved swap's id must not hide a later day's)."""
    if sport not in (None, "run"):
        kind = f"{kind}|{sport}"
    if day is not None:
        kind = f"{kind}|{day.isoformat()}"
    text = f"{plan_id}|{week_start.isoformat()}|{rule}|{kind}|v{REVIEW_RULES_VERSION}"
    return "c" + hashlib.sha256(text.encode("ascii")).hexdigest()[:16]


def _weeks(plan: Mapping[str, Any]) -> List[Dict[str, Any]]:
    weeks = plan.get("weeks")
    return [w for w in weeks if isinstance(w, dict)] if isinstance(weeks, list) else []


def _week_of(plan: Mapping[str, Any], start: str) -> Optional[Dict[str, Any]]:
    return next(
        (
            w
            for w in _weeks(plan)
            if w.get("start") == start
            or (str(w.get("start")) <= start <= str(w.get("end")) and w.get("kind") == "week0")
        ),
        None,
    )


def _run_km(run: Optional[Run]) -> Optional[float]:
    """A linked activity's km for a run session: None when not given or when the activity is not a run (v4: a
    brick run linked to the multisport activity of its whole brick counts as a run without a distance)."""
    if run is None or run.km is None or run.sport not in (None, "run"):
        return None
    return float(run.km)


def _runs(week: Mapping[str, Any]) -> List[Dict[str, Any]]:
    return [
        s
        for s in week.get("sessions") or []
        if isinstance(s, dict) and s.get("role") not in ("race", "b_race") and session_sport(s) == "run"
    ]


def done_km(
    body: Mapping[str, Any],
    links: Mapping[str, Optional[str]],
    linked: Optional[Mapping[str, Optional[int]]] = None,
    runs: Optional[Mapping[int, Run]] = None,
) -> Dict[str, float]:
    """Session key -> the km already run for it (as week_facts counts them: a done or partial run up to the
    planned km; a done run without a distance the planned km, a partial one nothing). Unlisted keys: nothing."""
    out: Dict[str, float] = {}
    for s in sessions_of(body):
        status = links.get(s.key)
        if status not in DONE + PARTIAL:
            continue
        aid = (linked or {}).get(s.key)
        run = (runs or {}).get(aid) if aid is not None else None
        km = _run_km(run)
        got = km if km is not None else (s.km if status in DONE else 0.0)
        out[s.key] = min(float(got), float(s.km))
    out.update(done_sport(body, links, linked, runs))  # v4: a ride's minutes, a swim's metres
    return out


class _StoredPaces(pe.Paces):
    """The pace bands the stored plan's own sessions carry (easy, long, strides), so a patched session gets the
    bands its neighbours have; the easy and long bands `factor` times (the easy-band slowdown)."""

    def __init__(self, bands: Mapping[str, Tuple[float, float]], factor: float = 1.0) -> None:
        super().__init__(pe.MetersPerSecond(1.0) if bands else None, None, pe.RULES)
        self.bands = dict(bands)
        self.factor = factor

    def band(self, name: Optional[str]) -> Optional[Tuple[pe.MetersPerSecond, pe.MetersPerSecond]]:
        b = self.bands.get(name or "")
        if b is None:
            return None
        f = self.factor if name in ("easy", "long") else 1.0
        return pe.MetersPerSecond(round(b[0] * f, 3)), pe.MetersPerSecond(round(b[1] * f, 3))

    def raw_band(self, name: Optional[str]) -> Optional[Tuple[float, float]]:
        b = self.band(name)  # the stored bands were inside the speed limits when the plan was built
        return None if b is None else (float(b[0]), float(b[1]))


def _speed(step: Any) -> Optional[Tuple[float, float]]:
    v = step.get("speed_mps") if isinstance(step, dict) else None
    return (float(v[0]), float(v[1])) if isinstance(v, list) and len(v) == 2 else None


def _bands(body: Mapping[str, Any]) -> Dict[str, Tuple[float, float]]:
    out: Dict[str, Tuple[float, float]] = {}
    for w in _weeks(body):
        for s in _runs(w):
            steps = [st for st in s.get("steps") or [] if isinstance(st, dict)]
            first = _speed(steps[0]) if steps else None
            if s.get("role") in ("easy", "long") and first:
                out.setdefault(str(s["role"]), first)
            if s.get("role") == "strides":
                if first:
                    out.setdefault("easy", first)
                for st in steps:
                    for c in st.get("steps") or [] if st.get("type") == "repeat" else []:
                        if isinstance(c, dict) and c.get("type") == "interval" and _speed(c):
                            out.setdefault("strides", _speed(c) or (0.0, 0.0))
    return out


def _floor_m(meters: float) -> float:
    return float(int(max(meters, 0.0) // 100) * 100)


def session_sport(s: Mapping[str, Any]) -> str:
    """A stored session's sport: its "sport" (v4), else run (plan_sports.session_sport, not by its key's slot)."""
    return plan_sports.session_sport(s, by_slot=False)


def runs_only(body: Mapping[str, Any]) -> bool:
    """True for a plan of runs only: its stored inputs name no other sport (sport run, plan_sports at most run)
    and it schedules no ride or swim. A4's slower bands (easy_band_slowdown) are only for such a plan:
    plan_multi.check_inputs refuses easy_band_slowdown in a triathlon or a plan of several sports, whose run
    planner never reads it, so a version storing it could not be checked again."""
    raw = body.get("inputs")
    inputs: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    given = inputs.get("plan_sports")
    listed = {str(x) for x in given} if isinstance(given, list) else set()
    return inputs.get("sport") in (None, "run") and listed <= {"run"} and plan_sports_of(body) in ([], ["run"])


def plan_sports_of(body: Any) -> List[str]:
    """The sports the stored plan schedules (its sessions other than the races), in the order run, bike, swim."""
    seen: Set[str] = set()
    for w in _weeks(body) if isinstance(body, Mapping) else []:
        for s in w.get("sessions") or []:
            if isinstance(s, dict) and s.get("role") not in ("race", "b_race"):
                seen.add(session_sport(s))
    return [x for x in SPORT_ORDER if x in seen]


def amount_of(s: Mapping[str, Any], sport: str) -> float:
    """A ride's minutes or a swim's metres (its "m", else its km)."""
    value = s.get(SPORT_FIELD[sport])
    if sport == "swim" and (not isinstance(value, (int, float)) or isinstance(value, bool)):
        km_value = s.get("km")
        value = (
            float(km_value) * 1000.0 if isinstance(km_value, (int, float)) and not isinstance(km_value, bool) else 0.0
        )
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _fmt_u(x: float, sport: str) -> str:
    return f"{int(round(x))} {SPORT_UNITS[sport]}"


def _round_u(x: float) -> float:
    return float(int(round(x)))


@dataclasses.dataclass(frozen=True)
class SportSession:
    key: str
    date: dt.date
    role: str
    amount: float
    raw: Mapping[str, Any]


def sport_sessions_of(body: Any, sport: str) -> List[SportSession]:
    """The stored plan's sessions of `sport` (not the races), by date."""
    out = []
    for w in _weeks(body) if isinstance(body, Mapping) else []:
        for s in w.get("sessions") or []:
            if (
                not isinstance(s, dict)
                or session_sport(s) != sport
                or s.get("role") in ("race", "b_race")
                or not isinstance(s.get("role"), str)
            ):
                continue
            try:
                day = dt.date.fromisoformat(str(s.get("date")))
            except ValueError:
                continue
            out.append(SportSession(str(s.get("key")), day, str(s["role"]), amount_of(s, sport), s))
    return sorted(out, key=lambda x: (x.date, x.key))


def _act_amount(act: Optional[Run], sport: str) -> Optional[float]:
    """A linked activity's volume in the sport's unit, or None (not of that sport, or not given)."""
    if act is None or (act.sport is not None and act.sport != sport):
        return None
    if sport == "bike":
        return act.minutes
    return float(act.km) * 1000.0 if act.km is not None else None


def _done_amount(
    s: SportSession,
    status: Optional[str],
    linked: Optional[Mapping[str, Optional[int]]],
    acts: Optional[Mapping[int, Run]],
    sport: str,
) -> float:
    aid = (linked or {}).get(s.key)
    got = _act_amount((acts or {}).get(aid) if aid is not None else None, sport)
    if got is None:
        got = s.amount if status in DONE else 0.0
    return min(float(got), s.amount)


def done_sport(
    body: Mapping[str, Any],
    links: Mapping[str, Optional[str]],
    linked: Optional[Mapping[str, Optional[int]]] = None,
    acts: Optional[Mapping[int, Run]] = None,
) -> Dict[str, float]:
    """Session key -> the volume already done for each ride (minutes) and swim (metres), as done_km counts a
    run's km."""
    out: Dict[str, float] = {}
    for sport in SPORT_UNITS:
        for s in sport_sessions_of(body, sport):
            status = links.get(s.key)
            if status in DONE + PARTIAL:
                out[s.key] = _done_amount(s, status, linked, acts, sport)
    return out
