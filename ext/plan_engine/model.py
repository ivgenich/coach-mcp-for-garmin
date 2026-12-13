"""The planned all-sport ACWR (plan_engine, rule 12): the load model, each day's load and the ACWR's days.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
import re
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import plan_sports

from plan_engine.rules import DISTANCES, Meters, RULES, Seconds
from plan_engine.sessions import hard_seconds, make_session, Session, session_key, session_seconds, Step
from plan_engine.planners import _planner
from plan_engine.inputs import BRace, PlanInputs, Snapshot
from plan_engine.weeks import Context, Week
from plan_engine.paces import realistic_goal_s
from plan_engine.calendar import calendar_volume_text


# --- planned all-sport ACWR (rules v2, item 12) ---------------------------------------------------------------


@dataclasses.dataclass
class LoadModel:
    """Planned daily training load: minutes x the sport's load per minute from the recent activity list.
    Days up to today carry the recorded loads, later days the plan's runs, the B races and the fixed calendar
    sessions. enforced: the model tracked Garmin's reported ratio within the tolerance on enough check days."""

    lpm: Dict[str, float]  # load per minute by sport group ("all": every sport)
    run_mps: Optional[float]  # the recorded runs' mean speed (minutes of a run without LT speed)
    actual: Dict[dt.date, float]  # recorded load per day, up to today
    fixed: Dict[dt.date, float]  # fixed calendar sessions' planned load per day (today if not done yet)
    checks: List[Dict[str, Any]]
    enforced: bool
    reason: Optional[str]
    cuts: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    deciding_gap: Optional[float] = None  # the min_checks-th smallest gap (unrounded): enforced at <= tolerance


def _ratio(acute: float, chronic: float) -> Optional[float]:
    return acute / chronic if chronic > 0 else None


def acwr_on(day: dt.date, loads: Mapping[dt.date, float], rules: Mapping[str, Any] = RULES) -> Optional[float]:
    """Acute:chronic ratio on `day`: the load of the last 7 days over the last 28 days' load / 4 (both
    ending on `day`), as Garmin's weekly scale; None while the chronic load is 0."""
    a = rules["acwr"]
    acute_n, chronic_n = int(a["acute_days"]), int(a["chronic_days"])
    acute = sum(loads.get(day - dt.timedelta(days=i), 0.0) for i in range(acute_n))
    chronic = sum(loads.get(day - dt.timedelta(days=i), 0.0) for i in range(chronic_n)) * acute_n / chronic_n
    return _ratio(acute, chronic)


def load_model(snap: Snapshot, ctx: Context, plan_sport: str = "run") -> LoadModel:
    """The planned-load model of this snapshot and whether it is enforced (see LoadModel). v4: `plan_sport` is the
    sport of the plan's own sessions; another sport than run without a load rate of its own takes the all-sport
    rate (session_load; plan_multi warns load_rate_fallback)."""
    rules = ctx.rules
    a = rules["acwr"]
    minutes: Dict[str, float] = {}
    loads: Dict[str, float] = {}
    counts: Dict[str, int] = {}
    run_m = run_s = 0.0
    actual: Dict[dt.date, float] = {}
    for act in snap.activity_load:
        if act.date > snap.today or act.seconds <= 0 or act.load < 0:
            continue
        actual[act.date] = actual.get(act.date, 0.0) + act.load
        for sport in (act.sport, "all"):
            minutes[sport] = minutes.get(sport, 0.0) + act.seconds / 60.0
            loads[sport] = loads.get(sport, 0.0) + act.load
            counts[sport] = counts.get(sport, 0) + 1
        if act.sport == "run" and act.meters > 0:
            run_m += act.meters
            run_s += act.seconds
    lpm = {k: loads[k] / minutes[k] for k in sorted(minutes) if minutes[k] > 0}
    mean_min = {k: minutes[k] / counts[k] for k in minutes}
    fixed: Dict[dt.date, float] = {}
    for f in snap.fixed:
        # a session today counts while nothing is recorded today (not done yet)
        if f.own or f.date < snap.today or (f.date == snap.today and snap.today in actual):
            continue
        rate = lpm.get(f.sport, lpm.get("all"))
        mins = f.minutes if f.minutes is not None and f.minutes > 0 else mean_min.get(f.sport, mean_min.get("all"))
        if rate is not None and mins is not None:
            fixed[f.date] = fixed.get(f.date, 0.0) + rate * mins
    checks: List[Dict[str, Any]] = []
    gaps: List[float] = []  # unrounded: the tolerance is compared with the real gap, not the shown one
    for g in sorted(snap.garmin_load, key=lambda x: x.date, reverse=True):
        model = acwr_on(g.date, actual, rules)
        garmin = _ratio(g.acute, g.chronic)
        if model is None or garmin is None:
            continue
        gaps.append(abs(model - garmin))
        checks.append(
            {
                "date": g.date.isoformat(),
                "model": round(model, 2),
                "garmin": round(garmin, 2),
                "gap": round(abs(model - garmin), 2),
                "signed_gap": round(model - garmin, 2),
            }
        )
    tol = float(a["track_tolerance"])
    need = int(a["min_checks"])
    reason: Optional[str] = None
    close = sum(1 for gap in gaps if gap <= tol + 1e-9)
    rated = plan_sport in lpm or (plan_sport != "run" and "all" in lpm)
    if not rated:
        reason = (
            "no recorded run with a Garmin training load, so planned runs have no load"
            if plan_sport == "run"
            else "no recorded activity with a Garmin training load, so planned sessions have no load"
        )
    elif len(checks) < need:
        reason = (
            f"Garmin's acute and chronic load were read on {len(checks)} of the check days (at least "
            f"{need} needed), so the model could not be compared with Garmin's"
        )
    elif close < need:
        reason = (
            f"the model is within {tol} of Garmin's ratio on {close} of {len(checks)} check days (at least "
            f"{need} needed), so the planned ratio is only reported"
        )
    run_mps = run_m / run_s if run_s > 0 else None
    deciding = sorted(gaps)[need - 1] if rated and len(gaps) >= need else None
    return LoadModel(lpm, run_mps, actual, fixed, checks, reason is None, reason, deciding_gap=deciding)


def b_race_minutes(b: BRace, model: Optional[LoadModel], rules: Mapping[str, Any] = RULES) -> float:
    """A B race's estimated duration: the documented default of its kind (rules acwr.b_race_minutes); a run
    race is a half marathon at the recorded mean run speed (else, or without a load model, that default)."""
    table = rules["acwr"]["b_race_minutes"]
    if b.kind == "run" and model is not None and model.run_mps:
        return float(DISTANCES["half"]) / model.run_mps / 60.0
    if b.kind not in table:  # v4 (step E): the kinds added in 1.2
        return float((rules.get("b_race_v4") or RULES["b_race_v4"])["minutes"][b.kind])
    return float(table[b.kind])


def race_sessions_json(
    week_list: List[Dict[str, Any]],
    weeks: Sequence[Week],
    inputs: PlanInputs,
    model: Optional[LoadModel],
    rules: Mapping[str, Any],
    a_minutes: Optional[float] = None,
    a_km: Any = ...,
) -> None:
    """The race sessions of an answer's weeks, with the numbers the plan knows (app test 8a: a triathlon's race
    had minutes null and km the sum of its legs; a B race km 0.0, minutes null and, in a run plan, no sport, so
    a bike B race read as a 0 km run, while the load model counts its minutes). A B race: its sport when it is
    not a run (its kind's, "tri" for a triathlon), the minutes the load model counts (b_race_minutes) and km
    null (no distance is planned). The A race: a_minutes when its own steps give none (a triathlon's event, a run's goal or
    prediction), and a_km when given (a triathlon: null, its legs are in the structure). The days a rebuilt
    plan keeps as stored are left as they are."""
    raw = {s.key for w in weeks for s in w.sessions if s.raw is not None}
    b_of = {b.date.isoformat(): b for b in inputs.b_races}
    for wj in week_list:
        for sj in wj.get("sessions") or []:
            if sj.get("key") in raw:
                continue
            if sj.get("role") == "b_race" and sj.get("date") in b_of:
                b = b_of[sj["date"]]
                sj.update(km=None, minutes=int(round(b_race_minutes(b, model, rules))))
                # its sport only when it is not a run, as every session's (a run B race keeps the bytes of a run
                # plan, which has no sport anywhere)
                sport = plan_sports.B_RACE_KIND_SPORT.get(b.kind, "run")
                if sport != "run":
                    sj["sport"] = sport
                else:
                    sj.pop("sport", None)
            elif sj.get("role") == "race":
                if sj.get("minutes") is None and a_minutes:
                    sj["minutes"] = int(round(float(a_minutes)))
                if a_km is not ...:
                    sj["km"] = a_km


def run_race_minutes(inputs: PlanInputs, snap: Snapshot, rules: Mapping[str, Any]) -> Optional[float]:
    """A run A race's minutes when its race step has no pace: the goal, else the time a plan without a goal paces
    from (realistic_goal_s: Garmin's prediction or the LT time)."""
    secs = inputs.goal_time_s or realistic_goal_s(inputs, snap, rules)
    return float(secs) / 60.0 if secs else None


def session_load(s: Session, ctx: Context) -> float:
    """A planned session's load: a run's estimated minutes (pace bands, else the recorded mean run speed) x
    the run load per minute; a B race's estimated minutes x the all-sport load per minute. The A race is not
    counted."""
    model = ctx.load
    if model is None:
        return 0.0
    if s.role == "b_race":
        b = ctx.b_race_on(s.date)
        rate = model.lpm.get("all")
        return b_race_minutes(b, model, ctx.rules) * rate if b is not None and rate is not None else 0.0
    if s.sport == "swim":  # v4 (step C): a swim's estimated minutes x the swim load per minute
        return _planner("swim").session_load(s, ctx)
    if s.counts and s.sport != "run":
        # v4: another sport's session (plan_multi): its timed steps' minutes x its sport's load per minute, the
        # all-sport rate without one
        rate = model.lpm.get(s.sport, model.lpm.get("all"))
        other = session_seconds(s, ctx.paces)
        return float(other) / 60.0 * rate if other is not None and rate is not None else 0.0
    if not s.counts or "run" not in model.lpm:
        return 0.0
    secs = session_seconds(s, ctx.paces)
    if secs is None:
        if not model.run_mps:
            return 0.0
        secs = Seconds(s.distance / model.run_mps)
    return float(secs) / 60.0 * model.lpm["run"]


def _report_days(w: Week, ctx: Context) -> List[dt.date]:
    """Week w's days whose planned ratio is reported: after today, before the A race."""
    return [d for d in w.days() if ctx.snapshot.today < d < ctx.inputs.race_date]


def _acwr_floor(w: Week, ctx: Context) -> float:
    return float(ctx.rules["acwr"]["min_keep_of_target"]) * (float(w.target) - w.cal_credit)


def calendar_credit_of(w: Week, sport: str) -> float:
    """D-cal: the long target week w's long calendar session of sport stands in for (0.0 without one)."""
    if sport == "run":
        return w.cal_credit
    v = w.volumes.get(sport)
    return v.cal_credit if v is not None else 0.0


def _planned(w: Week) -> float:
    return float(sum(s.distance for s in w.sessions if s.counts))


def placed_of(slot: str, measure: Callable[[Session], float]) -> Callable[[Week], float]:
    """A week's placed volume of one sport: `measure` summed over its counted sessions of that key slot (a run
    planner's weeks hold no brick runs, keyed "-brick")."""
    return lambda w: math.fsum(measure(s) for s in w.sessions if s.counts and s.key.endswith("-" + slot))


def volume_after_passes(
    warnings: Sequence[Dict[str, Any]],
    weeks: Sequence[Week],
    slot: str,
    placed: Callable[[Week], float],
    before: Mapping[dt.date, float],
    say: Callable[[Week], str],
    tol: float,
) -> None:
    """App test 6b and 6g: volume_capped describes a week as its planner built it. When the load cap later cut a
    session of that sport in the week (acwr_cut) or the athlete's edits changed its sessions (overrides.applied),
    the text goes on with what the week holds in the end ("...; then the load cap's cut left the week at 3100 of
    3800 m"), so it never states a total the week no longer holds (a fictional 10K with swims said "the week ends
    at 3200 of 3800 m" beside 3100 m of swims; a gran fondo week emptied by edits kept "easy rides stop at 90
    min").
    `warnings`: that sport planner's own; `before`: each week's placed volume before the edits (empty without
    edits); `say(w)`: the week's final "placed of target unit"."""
    by = {w.start.isoformat(): w for w in weeks}
    for x in warnings:
        if x.get("id") != "volume_capped" or not x.get("dates") or "; then " in str(x.get("detail")):
            continue
        w = by.get(str(x["dates"][0]))
        if w is None:
            continue
        causes = []
        if any(k.endswith("-" + slot) and float(op[2]) < float(op[1]) for k, op in w.acwr_ops.items()):
            causes.append("the load cap's cut (acwr_cut)")
        now = placed(w)
        if abs(now - before.get(w.start, now)) > tol:
            causes.append("your edits (overrides.applied)")
        if causes and now <= tol and w.start in before and "your edits (overrides.applied)" in causes:
            # C15 (1.2.2): a week the edits emptied keeps no reason of the week as built, which no longer holds
            # (a gran fondo week with every ride rested opened "every ride day holds a long or quality ride, so
            # the week ends below its target"): what it was planned at, then the edits
            x["detail"] = (
                f"week {w.number} was planned at {calendar_volume_text(slot, before[w.start])}; then "
                f"{' and '.join(causes)} left the week at {say(w)}"
            )
        elif causes:
            x["detail"] = f"{x['detail']}; then {' and '.join(causes)} left the week at {say(w)}"


_B_HELD = re.compile(r"^the long (run|ride) is (held at|an easy run of) ([\d.]+) (km|min), ")


def long_of(weeks: Sequence[Week], slot: str, shown: Callable[[Session], Any]) -> Dict[Tuple[dt.date, str], Any]:
    """Each day's long and easy session of one sport, as the answer shows it (`shown`), by (day, role):
    held_after_passes' "before"."""
    return {
        (s.date, s.role): shown(s)
        for w in weeks
        for s in w.sessions
        if s.role in ("long", "easy") and s.counts and s.key == session_key(s.date, slot)
    }


def held_after_passes(
    warnings: Sequence[Dict[str, Any]],
    weeks: Sequence[Week],
    slot: str,
    shown: Callable[[Session], Any],
    before: Mapping[Tuple[dt.date, str], Any],
) -> None:
    """Fuzz of the warning-number checker (round 5): b_race_capped says "the long run is held at 7.0 km" (or "the
    long ride ... at 30 min") when rule 7 caps it, before the week's own later passes: a small week's cut
    (_cap_week), a long ride that gives way so an easy ride fits (_event_long_yields), the load cap's cut or the
    athlete's edits can take that long session further down or off its day, and the text then named a number
    the day no longer held. The text goes on with what the day holds in the end ("...; then fitting the week's
    target left it at 6.7 km", "...; then the load cap's cut (acwr_cut) left no long ride that day"). The same
    for a held long run that became an easy run of its km ("the long run is an easy run of 4.2 km, ...": the
    day's easy run, "left no run that day" when it is gone).
    `before`: each day's long and easy session before the edits (long_of; empty without edits)."""
    longs = long_of(weeks, slot, shown)
    by_day = {d: w for w in weeks for d in w.days()}
    for x in warnings:
        m = _B_HELD.match(str(x.get("detail", "")))
        if x.get("id") != "b_race_capped" or m is None or not x.get("dates") or "; then " in str(x["detail"]):
            continue
        if (m[1] == "run") != (slot == "run"):
            continue
        day = dt.date.fromisoformat(str(x["dates"][0]))
        role = "long" if m[2] == "held at" else "easy"
        now = longs.get((day, role))
        if now is not None and str(now) == m[3]:
            continue
        w = by_day.get(day)
        cut = w is not None and any(
            k.startswith(day.strftime("%Y%m%d")) and k.endswith("-" + slot) and float(op[2]) < float(op[1])
            for k, op in w.acwr_ops.items()
        )
        cause = (
            "your edits (overrides.applied)"
            if before and before.get((day, role)) != now
            else "the load cap's cut (acwr_cut)"
            if cut
            else "fitting the week's target"
        )
        gone = f"no long {m[1]}" if role == "long" else f"no {m[1]}"
        x["detail"] = (
            f"{x['detail']}; then {cause} left it at {now} {m[4]}"
            if now is not None
            else f"{x['detail']}; then {cause} left {gone} that day"
        )


# Rule 4's smallest quality sessions (quality_work's minimums): an ACWR cut takes reps off down to these.
QUALITY_MIN_REPS = {"threshold": 1, "intervals": 3}
EASY_ROLES = ("easy", "strides")


def _built_m(w: Week, s: Session) -> float:
    """A session's distance before the ACWR cuts of its week."""
    op = w.acwr_ops.get(s.key)
    return float(op[1]) if op is not None else float(s.distance)


def _cap_sessions(weeks: Sequence[Week], ctx: Context) -> List[Tuple[Week, Session, bool]]:
    """The plan as the ratio cap counts it: (week, session, an ACWR cut may change it). A session a reduce-only
    override (easy, cap_km, rest, cap_week_km) changed or removed counts as it was before that override and is
    never cut: easing a run never makes the cap cut another one."""
    out: List[Tuple[Week, Session, bool]] = []
    for w in weeks:
        for s in w.sessions:
            was = ctx.cap_as.get(s.key)
            out.append((w, s, True) if was is None else (w, dataclasses.replace(was, date=s.date), False))
    for key in sorted(ctx.cap_ghosts):
        gw, g = ctx.cap_ghosts[key]
        out.append((gw, g, False))
    return out


def _loads_of(sessions: Iterable[Session], ctx: Context) -> Dict[dt.date, float]:
    model = ctx.load
    if model is None:
        return {}
    out = dict(model.actual)
    for d, v in model.fixed.items():
        out[d] = out.get(d, 0.0) + v
    for s in sessions:
        if s.date > ctx.snapshot.today:
            out[s.date] = out.get(s.date, 0.0) + session_load(s, ctx)
    return out


def day_loads(weeks: Sequence[Week], ctx: Context) -> Dict[dt.date, float]:
    """Load per day: recorded up to today, then the fixed sessions, the B races and the plan's runs."""
    return _loads_of((s for w in weeks for s in w.sessions), ctx)


def acwr_cap_days(
    weeks: Sequence[Week], ctx: Context, days: Optional[Iterable[dt.date]] = None
) -> List[Tuple[dt.date, float, Week]]:
    """(day, ratio, owner week) of the days the cap acts on (all of them, or those of `days`): after today and
    before the A race (a B race day too: its mini-taper runs can lower it), with a planned run in the 7
    days ending on it (a cut of one lowers the ratio). The ratio is measured on the plan as the cap counts it;
    the owner is the week of the latest such run."""
    today, race = ctx.snapshot.today, ctx.inputs.race_date
    view = _cap_sessions(weeks, ctx)
    loads = _loads_of((s for _w, s, _c in view), ctx)
    runs = sorted(
        ((s.date, w.number, w) for w, s, _c in view if s.counts and s.date > today), key=lambda x: (x[0], x[1])
    )
    if days is None:
        days = [today + dt.timedelta(days=i) for i in range(1, (race - today).days)]
    acute_n = int(ctx.rules["acwr"]["acute_days"])
    out = []
    for d in days:
        if not today < d < race:
            continue
        lo = d - dt.timedelta(days=acute_n - 1)
        inside = [x for x in runs if lo <= x[0] <= d]
        if not inside:
            continue
        r = acwr_on(d, loads, ctx.rules)
        if r is not None:
            out.append((d, r, inside[-1][2]))
    return out


def _easy_share_ok(sessions: Sequence[Session], ctx: Context) -> bool:
    """Rule 4 as the invariant easy_share measures it: quality work at most 20% of the week's time."""
    hard = sum(hard_seconds(s, ctx.paces)[0] for s in sessions if s.counts)
    total = sum(hard_seconds(s, ctx.paces)[1] for s in sessions if s.counts)
    return not easy_share_over(hard, total, float(ctx.rules["easy_share_min"]))


def _fewer_reps(s: Session, ctx: Context) -> Optional[Session]:
    """A quality session one rep (marathon pace: 1 km) shorter, or None at rule 4's smallest session."""
    r, paces = ctx.rules, ctx.paces
    work = [st for st in _leaves(s.steps) if st.kind == "interval" and st.band == s.role]
    if not work:
        return None
    rep = float(work[0].value)
    if s.role == "mp":
        if rep - 1000.0 < float(r["mp_min_km"]) * 1000.0:
            return None
        return make_session(s.key, s.date, "mp", Meters(0.0), paces, r, (Meters(rep - 1000.0), Meters(rep - 1000.0)))
    times = next((st.times for st in s.steps if st.kind == "repeat"), 1)
    if times - 1 < QUALITY_MIN_REPS[s.role]:
        return None
    return make_session(s.key, s.date, s.role, Meters(0.0), paces, r, (Meters((times - 1) * rep), Meters(rep)))


def acwr_long_floor_m(ctx: Context) -> float:
    """The shortest a load-cap cut takes a long run: the long-run classifier's 15 km, or a shorter distance's
    smallest long run (its feasibility min_long_km: 8 km for a 5K, 12 km for a 10K)."""
    r = ctx.rules
    own = float(r["feasibility"][ctx.inputs.rules_distance]["min_long_km"])
    return min(float(r["long_km_by_classifier"]), own) * 1000.0


def acwr_taken(w: Week) -> float:
    """What the load cap's cuts took off week w (its unit)."""
    return math.fsum(float(op[1]) - float(op[2]) for op in w.acwr_ops.values())


def _leaves(steps: Iterable[Step]) -> Iterable[Step]:
    for st in steps:
        if st.kind == "repeat":
            yield from _leaves(st.children)
        else:
            yield st


def easy_share_over(hard: float, total: float, share_min: float) -> bool:
    """80% easy (rule 9; a ride's 80%, a swim's 70%): True when the quality share of `total` passes 1 - share_min."""
    return total > 0 and hard / total > 1 - share_min + 1e-6
