"""Steps and sessions (plan_engine): Step, Session, Paces, the step builders and make_session.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

import plan_sports

from plan_engine.rules import _floor_m, FALLBACK_JOG_MPS, HARD_ROLES, Meters, MetersPerSecond, QUALITY_ROLES, Seconds


# --- steps and sessions ---------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Step:
    """One workout step: kind warmup | interval | recovery | cooldown | repeat. end distance | time; value in
    metres or seconds. band names the pace band of its target (None: no target). A repeat holds children."""

    kind: str
    end: str = "distance"
    value: float = 0.0
    band: Optional[str] = None
    times: int = 1
    children: Tuple["Step", ...] = ()


@dataclasses.dataclass
class Session:
    key: str
    date: dt.date
    role: str
    distance: Meters
    steps: Tuple[Step, ...] = ()
    note: str = ""
    advice: str = ""  # a fixed server text for the athlete (rule 7), the session's "note" in the answer
    # an existing plan rebuilt (build_plan(history=...)): the stored version's session JSON of a day up to today,
    # answered as it is (history: never planned, moved or cut again)
    raw: Optional[Dict[str, Any]] = None
    # v4: the session's sport (plan_sports.SPORTS); written in the answer only when it is not a run
    sport: str = "run"

    @property
    def history(self) -> bool:
        return self.raw is not None

    @property
    def hard_or_long(self) -> bool:
        return self.role in HARD_ROLES

    @property
    def is_run(self) -> bool:
        return self.sport == "run" and self.role not in ("b_race",)

    @property
    def counts(self) -> bool:
        """Counted in the week's km (the races are not)."""
        return self.role not in ("race", "b_race")


class Paces:
    """The pace bands of one plan: fractions of the LT speed, marathon pace from the goal or the prediction,
    and the intervals and threshold bands from Garmin's 5K/10K predictions when there are some (anchored)."""

    def __init__(
        self,
        lt: Optional[MetersPerSecond],
        mp: Optional[MetersPerSecond],
        rules: Mapping[str, Any],
        easy_slowdown: float = 0.0,
        anchored: Optional[Mapping[str, Tuple[float, float]]] = None,
        mp_estimate: Optional[float] = None,
    ):
        self.lt = lt
        self.mp = mp
        # a race-pace speed for time estimates only (never a pace target): feasibility's corrected goal, set by
        # context(); hard_seconds() times MP work with it when there is no MP (no goal and no prediction)
        self.mp_estimate = mp_estimate
        self.rules = rules
        self.easy_slowdown = easy_slowdown  # the easy and long bands this share slower (Stage 4, rule A4)
        self.anchored: Dict[str, Tuple[float, float]] = dict(anchored or {})  # anchored_bands()
        # how the structure text names the "mp" band: a marathon's marathon pace; any other race's race pace
        # (context() sets it; a 5K, 10K, half or triathlon run trains and races at its own race pace, not a
        # marathon's: 1.2.0 app test, "mp" in a 10K's race step)
        self.mp_label = "mp"
        lo, hi = rules["speed_limits_mps"]
        self.limits = (float(lo), float(hi))

    def band(self, name: Optional[str]) -> Optional[Tuple[MetersPerSecond, MetersPerSecond]]:
        """The band in m/s (3 decimals), or None: no LT speed or MP, or outside speed_limits_mps (see
        out_of_limits())."""
        raw = self.raw_band(name)
        if raw is None or raw[0] < self.limits[0] or raw[1] > self.limits[1]:
            return None
        return MetersPerSecond(round(raw[0], 3)), MetersPerSecond(round(raw[1], 3))

    def out_of_limits(self, name: Optional[str]) -> bool:
        """The band is known but outside speed_limits_mps, so its steps carry no pace target."""
        raw = self.raw_band(name)
        return raw is not None and (raw[0] < self.limits[0] or raw[1] > self.limits[1])

    def raw_band(self, name: Optional[str]) -> Optional[Tuple[float, float]]:
        """The band before the speed limits; None without an LT speed (or MP for "mp")."""
        if name is None or self.lt is None:
            return None
        if name in self.anchored:
            low, high = self.anchored[name]
        elif name == "mp":
            if self.mp is None:
                return None
            w = float(self.rules["mp_band"])
            low, high = self.mp * (1 - w), self.mp * (1 + w)
        else:
            f_lo, f_hi = self.rules["bands_of_lt"][name]
            low, high = self.lt * f_lo, self.lt * f_hi
        if name in ("easy", "long"):
            if self.mp is not None:  # the fast end at least easy/long_min_s_slower_than_mp s/km slower than MP
                gap = float(self.rules["pace_anchors"][f"{name}_min_s_slower_than_mp"])
                cap = 1000.0 / (1000.0 / self.mp + gap)
                if high > cap:
                    low, high = min(low, cap * low / high), cap
            if self.easy_slowdown:
                low, high = low * (1 - self.easy_slowdown), high * (1 - self.easy_slowdown)
        return float(low), float(high)

    def mid(self, name: Optional[str]) -> Optional[MetersPerSecond]:
        b = self.band(name)
        return None if b is None else MetersPerSecond((b[0] + b[1]) / 2)

    def jog(self) -> MetersPerSecond:
        return self.mid("easy") or FALLBACK_JOG_MPS


def step_distance(step: Step, paces: Paces) -> Meters:
    if step.kind == "repeat":
        return Meters(step.times * sum(step_distance(c, paces) for c in step.children))
    if step.end == "distance":
        return Meters(step.value)
    return Meters(step.value * (paces.mid(step.band) or paces.jog()))


def step_seconds(step: Step, paces: Paces) -> Optional[Seconds]:
    """Estimated time at the band's middle; None without the LT speed."""
    if step.kind == "repeat":
        parts = [step_seconds(c, paces) for c in step.children]
        if any(p is None for p in parts):
            return None
        return Seconds(step.times * sum(p for p in parts if p is not None))
    if step.end == "time":
        return Seconds(step.value)
    speed = paces.mid(step.band or "easy")
    return None if speed is None else Seconds(step.value / speed)


def session_seconds(s: Session, paces: Paces) -> Optional[Seconds]:
    parts = [step_seconds(st, paces) for st in s.steps]
    if not parts or any(p is None for p in parts):
        return None
    return Seconds(sum(p for p in parts if p is not None))


def _estimated_seconds(st: Step, paces: Paces) -> Optional[Seconds]:
    """step_seconds(), and for a distance step whose band has no pace target its time at the middle of the band
    before the speed limits (a band outside them), or, for marathon-pace work without an MP (no goal, no
    prediction), at paces.mp_estimate (else the marathon's corrected goal, 0.93 x LT): so a session's work and
    its total are both in seconds. None without an LT speed."""
    secs = step_seconds(st, paces)
    if secs is None and st.end == "distance" and paces.lt is not None:
        raw = paces.raw_band(st.band or "easy")
        speed = (raw[0] + raw[1]) / 2 if raw is not None else None
        if speed is None and st.band == "mp":
            speed = paces.mp_estimate or paces.lt * float(paces.rules["feasibility"]["marathon"]["corrected_of_lt"])
        if speed:
            secs = Seconds(st.value / speed)
    return secs


def hard_seconds(s: Session, paces: Paces) -> Tuple[float, float]:
    """(seconds at quality pace, total seconds) of a session: the interval steps of a quality role count. Both
    in metres instead when there is no LT speed (no time can be estimated)."""

    def walk(steps: Iterable[Step], times: int) -> Tuple[float, float]:
        hard = total = 0.0
        for st in steps:
            if st.kind == "repeat":
                h, t = walk(st.children, times * st.times)
            else:
                secs = _estimated_seconds(st, paces)
                t = float(secs if secs is not None else step_distance(st, paces)) * times
                h = t if st.kind == "interval" and st.band in ("threshold", "intervals", "mp") else 0.0
            hard += h
            total += t
        return hard, total

    if paces.lt is None:  # by distance when no time can be estimated

        def walk_m(steps: Iterable[Step], times: int) -> Tuple[float, float]:
            hard = total = 0.0
            for st in steps:
                if st.kind == "repeat":
                    h, t = walk_m(st.children, times * st.times)
                else:
                    t = float(step_distance(st, paces)) * times
                    h = t if st.kind == "interval" and s.role in QUALITY_ROLES else 0.0
                hard += h
                total += t
            return hard, total

        return walk_m(s.steps, 1)
    return walk(s.steps, 1)


def easy_steps(distance: Meters) -> Tuple[Step, ...]:
    return (Step("interval", "distance", float(distance), "easy"),)


def long_steps(distance: Meters) -> Tuple[Step, ...]:
    return (Step("interval", "distance", float(distance), "long"),)


def strides_steps(distance: Meters, rules: Mapping[str, Any], paces: Paces) -> Tuple[Step, ...]:
    sr = rules["strides"]
    reps = Step(
        "repeat",
        times=int(sr["reps"]),
        children=(
            Step("interval", "distance", float(sr["m"]), "strides"),
            Step("recovery", "time", float(sr["jog_s"]), None),
        ),
    )
    rest = Meters(max(1000.0, float(distance) - step_distance(reps, paces)))
    return (Step("interval", "distance", float(_floor_m(rest)), "easy"), reps)


def quality_steps(role: str, work: Meters, rep: Meters, rules: Mapping[str, Any]) -> Tuple[Step, ...]:
    warm = Step("warmup", "distance", float(rules["warmup_m"]), "easy")
    cool = Step("cooldown", "distance", float(rules["cooldown_m"]), "easy")
    if role == "mp":
        return (warm, Step("interval", "distance", float(work), "mp"), cool)
    jog = float(rules["threshold_jog_s"] if role == "threshold" else rules["intervals_jog_s"])
    times = max(1, int(round(work / rep)))
    if times == 1:
        return (warm, Step("interval", "distance", float(rep), role), cool)
    return (
        warm,
        Step(
            "repeat",
            times=times,
            children=(Step("interval", "distance", float(rep), role), Step("recovery", "time", jog, None)),
        ),
        cool,
    )


def quality_work(
    role: str, target: Meters, rules: Mapping[str, Any], short: bool = False
) -> Optional[Tuple[Meters, Meters]]:
    """(work, rep length) for a quality session in a week of `target` metres, inside the dose caps; None
    when the week is too small for it. short ("<role>_short", a taper or race-week session): marathon pace at most
    taper_mp_km; threshold in 1 km reps, at most 3; intervals in 400 m reps, 3 to 6."""
    cap = target * float(rules["dose_caps"][role])
    if role == "threshold":
        rep = Meters(2000.0) if cap >= 4000 and not short else Meters(1000.0)
        reps = min(3 if short else 5, int(cap // rep))
        return (Meters(reps * rep), rep) if reps >= 1 else None
    if role == "intervals":
        for rep_m, lo, hi in ((400.0, 3, 6),) if short else ((1000.0, 3, 8), (400.0, 3, 10)):
            reps = int(cap // rep_m)
            if reps >= lo:
                return Meters(min(reps, hi) * rep_m), Meters(rep_m)
        return None
    top = float(rules["taper_mp_km"] if short else rules["mp_max_km"]) * 1000
    work = Meters(min(top, math.floor(cap / 1000.0) * 1000.0))
    return (work, work) if work >= float(rules["mp_min_km"]) * 1000 else None


SESSION_SLOTS = plan_sports.SESSION_SLOTS


def session_key(day: dt.date, slot: str = "run") -> str:
    """A session's key: the day the plan places it and its slot, "YYYYMMDD-run" (a run), "-race" (the A race) or
    "-b" (a B race); v4 adds "-bike", "-swim" and "-brick" (the run of a brick) for the multisport plans of later
    steps (plan_sports.SESSION_SLOTS; plan_store.SESSION_KEY_RE). A run plan has at most one session a day
    (one_run_per_day; no run on a race day), so the key is unique, and it does not depend on today: a plan
    rebuilt on a later day gives the same planned session the same key, and the stored rows, links and feedback (matched by key) still name the same
    session. An override that moves a session keeps its key (the day it was planned on)."""
    if slot not in SESSION_SLOTS:
        raise ValueError("plan_engine: unknown session slot")
    return f"{day.strftime('%Y%m%d')}-{slot}"


def make_session(
    key: str,
    date: dt.date,
    role: str,
    distance: Meters,
    paces: Paces,
    rules: Mapping[str, Any],
    work: Optional[Tuple[Meters, Meters]] = None,
) -> Session:
    if role == "long":
        steps = long_steps(distance)
    elif role == "strides":
        steps = strides_steps(distance, rules, paces)
    elif role in QUALITY_ROLES and work is not None:
        steps = quality_steps(role, work[0], work[1], rules)
    else:
        steps = easy_steps(distance)
    s = Session(key, date, role, distance, steps)
    s.distance = Meters(round(sum(step_distance(st, paces) for st in steps), 0))
    return s
