"""The planned all-sport ACWR (plan_engine, rule 12): the load model, each day's load, and the load cap's cuts, one
implementation for every sport.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
import re
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import plan_sports
from plan_engine.rules import _floor_m, a_an, DISTANCES, EPS_M, km, Meters, QUALITY_ROLES, RULES, Seconds
from plan_engine.sessions import hard_seconds, make_session, Session, session_key, session_seconds, Step
from plan_engine.planners import _planner
from plan_engine.inputs import BRace, PlanInputs, Snapshot
from plan_engine.weeks import BWindow, Context, Week
from plan_engine.paces import realistic_goal_s
from plan_engine.calendar import acwr_calendar_clause, calendar_volume_text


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


# --- the load cap's cuts, one implementation for every sport (rule 12) --------------------------------------------
# 1.2.4 (scan findings 4 and 5): the run, ride and swim planners each had their own copy of the cut finder, the
# loop that takes the cuts and the answer's acwr block, and the combined cap of a plan of several sports a fourth
# cut finder. They drifted: the rides', the swims' and the combined one cut a session a reduce-only override had
# changed (ctx.cap_as), which the run engine and the docs promise never happens. CapSport is what differs per
# sport; cap_may_cut, cap_cuts, enforce_cap, apply_cut and cap_answer are the rest, once.


@dataclasses.dataclass(frozen=True)
class CapSport:
    """One sport's part of the load cap: its unit, its sessions' size, its cuts and its texts."""

    sport: str  # the sessions it cuts (Session.sport)
    unit: str  # "km", "min" or "m": the cuts' keys and texts
    noun: str  # the acwr_cut text's "run km", "ride time", ...
    session_noun: str  # acwr_unplanned's and acwr_edited's "run", ...
    measure: Callable[[Session], float]  # a session's size: metres, a ride's seconds
    shown: Callable[[float], Any]  # a size in `unit` as the texts give it
    target: Callable[[Week], float]  # the week's target, in the measure
    credit: Callable[[Week], float]  # D-cal: the calendar's long session's credit
    rounded: Callable[[float], float]  # a cut rounded down to the sport's step
    shorter: Callable[[Week, Session, float, bool], Optional[Session]]  # (week, session, cut, long_ok)
    share_ok: Callable[[Sequence[Session]], bool]  # rule 4: the week's easy share
    drop_roles: Tuple[str, ...]  # the roles a cut may drop
    built: Callable[[], bool]  # the plan is built (no long session cut since)
    cut_step: float  # the share of the week's target one cut takes
    names: Mapping[str, str] = dataclasses.field(default_factory=dict)  # role names in the texts
    same_within: float = 50.0  # a size change the texts do not name


def cap_may_cut(s: Session, ctx: Context) -> bool:
    """A session the load cap may cut or drop: a counted one after today, not one already done (history) and not
    one a reduce-only override changed: the cap counts that one as it was built (ctx.cap_as) and never cuts it, so
    easing a session never makes the cap cut it or another one (every sport, docs/training-plan.md rule 12)."""
    return s.counts and not s.history and s.date > ctx.snapshot.today and s.key not in ctx.cap_as


def cap_built(w: Week, s: Session, measure: Callable[[Session], float]) -> float:
    """A session's size as built, before the load cap's cuts of its week."""
    op = w.acwr_ops.get(s.key)
    return float(op[1]) if op is not None else measure(s)


def cap_room(cs: CapSport, w: Week, ctx: Context) -> float:
    """What week w may still lose: never under min_keep_of_target x (its target less the calendar's credit)."""
    planned = math.fsum(cs.measure(s) for s in w.sessions if s.counts and s.sport == cs.sport)
    return planned - float(ctx.rules["acwr"]["min_keep_of_target"]) * (cs.target(w) - cs.credit(w))


def cap_cuts(
    cs: CapSport, w: Week, ctx: Context, day: dt.date, long_ok: bool
) -> List[Tuple[Session, Optional[Session]]]:
    """The cuts of week w that lower the planned ratio on `day`, best first: (session, its shorter version or None
    to drop it). Only w's sessions of the sport in the 7 days ending on `day` that the cap may cut (cap_may_cut),
    never taking the week under min_keep_of_target x its target. First shorter sessions, the largest cut for its
    length first (no role order), as the sport cuts them (cs.shorter: a quality session one rep shorter, the long
    one only while long_ok, an easy one 5% of the week's target shorter; each at the sport's floors); each only
    while the week keeps its easy share (or already missed it). Then dropping one of cs.drop_roles, never the
    week's first session (the days before its next one would pass to the week before, already cut), and only
    while the week keeps another (counted as the cap counts the week: a session a reduce-only override made easy
    is not another easy one)."""
    lo = day - dt.timedelta(days=int(ctx.rules["acwr"]["acute_days"]) - 1)
    mine = [s for s in w.sessions if s.counts and s.sport == cs.sport]
    if not mine:
        return []
    room = cap_room(cs, w, ctx)
    cut = cs.rounded(min(cs.cut_step * cs.target(w), room))
    first = min(s.date for s in mine)
    easy_kept = sum(1 for x in mine if (ctx.cap_as.get(x.key) or x).role in cs.drop_roles)
    shorter: List[Tuple[Tuple[float, str], Session, Session]] = []
    drops: List[Tuple[Tuple[float, str], Session]] = []
    for s in mine:
        if not cap_may_cut(s, ctx) or not lo <= s.date <= day:
            continue
        size = cs.measure(s)
        new = cs.shorter(w, s, cut, long_ok)
        if new is not None and 0.0 < size - cs.measure(new) <= room + EPS_M:
            rest = [new if x is s else x for x in w.sessions]
            if cs.share_ok(rest) or not cs.share_ok(w.sessions):
                shorter.append(((-(size - cs.measure(new)) / size, s.key), s, new))
        if s.role in cs.drop_roles and size <= room + EPS_M and easy_kept >= 2 and s.date > first:
            rest = [x for x in w.sessions if x is not s]
            if cs.share_ok(rest) or not cs.share_ok(w.sessions):
                drops.append(((size, s.key), s))
    return [(s, n) for _k, s, n in sorted(shorter, key=lambda x: x[0])] + [
        (s, None) for _k, s in sorted(drops, key=lambda x: x[0])
    ]


def apply_cut(
    w: Week,
    s: Session,
    new: Optional[Session],
    day: dt.date,
    ratio: float,
    measure: Callable[[Session], float] = lambda s: float(s.distance),
) -> None:
    """Takes one cut of week w (new None: drop s) and records it in w.acwr_ops [role, as built, now, date]; the
    week's first cut also records the day and ratio it was for and the week as it was (w.acwr_from)."""
    if not w.acwr_ops:
        w.acwr_first = (day, ratio)
        mine = [x for x in w.sessions if x.counts and x.sport == s.sport]
        before = math.fsum(measure(x) for x in mine)
        if before > w.acwr_from[0]:
            w.acwr_from = (before, len(mine))
    op = w.acwr_ops.setdefault(s.key, [s.role, measure(s), measure(s), s.date])
    if new is None:
        w.sessions.remove(s)
        op[2] = 0.0
    else:
        w.sessions[w.sessions.index(s)] = new
        op[2] = measure(new)


def enforce_cap(cs: CapSport, w: Week, ctx: Context) -> bool:
    """Rule 12 for week w: while the model is enforced and a day w answers for (its own days and, once the plan is
    built, up to 6 days after it, acwr_cap_days' owner) has a planned ratio above the limit, take the best cut
    (cap_cuts) for the highest such day that has one, and again, until no day is above the limit or none has a cut
    left (held: warning acwr_floor in the answer). True when it cut. Never raises a session."""
    model = ctx.load
    w.acwr_held = False
    if model is None or not model.enforced:
        return False
    limit = float(ctx.rules["acwr"]["max"])
    built = cs.built()
    days = [w.start + dt.timedelta(days=i) for i in range(13 if built else 7)]
    cut_any = False
    for _ in range(400):
        over = [(d, r) for d, r, owner in acwr_cap_days(ctx.all_weeks, ctx, days) if owner is w and r > limit + 1e-9]
        if not over:
            break
        for d, r in sorted(over, key=lambda x: (-x[1], x[0])):
            options = cap_cuts(cs, w, ctx, d, not built)
            if options:
                s, new = options[0]
                apply_cut(w, s, new, d, r, cs.measure)
                cut_any = True
                break
        else:
            w.acwr_held = True
            break
    return cut_any


def _run_shorter(w: Week, s: Session, cut: float, long_ok: bool, ctx: Context) -> Optional[Session]:
    """A run as the load cap shortens it: a quality run one rep shorter (down to rule 4's smallest), an easy or
    strides run `cut` shorter (not under the easy minimum), the long run (long_ok: only while the plan is built,
    before the later long runs step from it) `cut` shorter (run_long_floor). None: no such cut."""
    if s.role in QUALITY_ROLES:
        return _fewer_reps(s, ctx)
    if s.role in EASY_ROLES:
        return run_shorter_by(s, cut, float(ctx.rules["easy_min_km"]) * 1000.0, ctx)
    if s.role == "long" and long_ok:
        return run_shorter_by(s, cut, run_long_floor(w, s, ctx), ctx)
    return None


def run_shorter_by(s: Session, by: float, floor: float, ctx: Context) -> Optional[Session]:
    """Run s about `by` metres shorter in whole 100 m, not under `floor`; None when that takes off under 100 m."""
    new_m = _floor_m(max(floor, float(s.distance) - by))
    if float(s.distance) - new_m < 100.0:
        return None
    return make_session(s.key, s.date, s.role, new_m, ctx.paces, ctx.rules)


def run_long_floor(w: Week, s: Session, ctx: Context) -> float:
    """The shortest a load-cap cut takes a long run: acwr_long_floor_m, min_keep_of_target x it as built, and in a
    normal week the last normal week's long run (the next weeks' long runs step from it)."""
    low = max(acwr_long_floor_m(ctx), float(ctx.rules["acwr"]["min_keep_of_target"]) * _built_m(w, s))
    if w.kind == "normal":
        low = max(low, float(w.long_ref))
    return low


RUN_NAMES = {
    "easy": "easy run",
    "strides": "strides run",
    "long": "long run",
    "threshold": "threshold",
    "intervals": "intervals",
    "mp": "marathon pace",
}


def run_cap(ctx: Context) -> CapSport:
    """The runs' part of the load cap (a run plan, the run planner of a plan of several sports)."""
    return CapSport(
        sport="run",
        unit="km",
        noun="run km",
        session_noun="run",
        measure=lambda s: float(s.distance),
        shown=km,
        target=lambda w: float(w.target),
        credit=lambda w: float(w.cal_credit),
        rounded=lambda m: math.floor(m / 100.0 + 1e-9) * 100.0,
        shorter=lambda w, s, cut, long_ok: (
            _run_shorter(w, s, cut, long_ok, ctx) if (s.role in QUALITY_ROLES or cut >= 100.0) else None
        ),
        share_ok=lambda sessions: _easy_share_ok(sessions, ctx),
        drop_roles=EASY_ROLES,
        built=lambda: ctx.built_longs is not None,
        cut_step=float(ctx.rules["acwr"]["cut_step"]),
        names=RUN_NAMES,
    )


def _cut_options(
    weeks: Sequence[Week], ctx: Context, day: dt.date, owner: Week
) -> List[Tuple[Week, Session, Optional[Session]]]:
    """The runs' cuts for `day`, best first: those of the week that owns it (cap_cuts). Never an earlier week's: a
    cut there lowers the chronic load of the days a week after it and so raises their ratio. Empty: nothing
    is left to cut (the day is held)."""
    cs = run_cap(ctx)
    return [(owner, s, n) for s, n in cap_cuts(cs, owner, ctx, day, not cs.built())]


def enforce_acwr(w: Week, ctx: Context) -> bool:
    """Item 12 for a run week (enforce_cap with the runs' cuts)."""
    return enforce_cap(run_cap(ctx), w, ctx)


def _lost_after_cap(w: Week, ctx: Context) -> None:
    """Rule 11 said with the load cap (1.2.3): blocked_run_dropped quotes each lost run's km as the same week
    without blocked dates is filled, before the load cap. That week has more km than the blocked one, so the
    cap may cut there what it leaves alone here, and the plan without the blocked date then shows the run
    shorter, or not at all. w.blocked_capped: per lost run the cap would cut, the metres it would leave (0.0:
    dropped), found by the cap's own cuts (enforce_acwr) on that week in w's place, as the plan stands when w
    is placed; w is left as it was."""
    w.blocked_capped = {}
    if not w.blocked_lost or w.blocked_dry is None or ctx.load is None or not ctx.load.enforced:
        return
    saved = (w.sessions, w.acwr_from, w.acwr_held, w.acwr_ops, w.acwr_first)
    w.sessions, w.acwr_from, w.acwr_ops, w.acwr_first = list(w.blocked_dry), (0.0, 0), {}, None
    try:
        if enforce_acwr(w, ctx):
            left = {s.date: float(s.distance) for s in w.sessions if s.counts}  # a quality run lost too
            w.blocked_capped = {d: left.get(d, 0.0) for d, _role, m in w.blocked_lost if left.get(d, 0.0) < m - EPS_M}
    finally:
        w.sessions, w.acwr_from, w.acwr_held, w.acwr_ops, w.acwr_first = saved


def _cut_text(cs: CapSport, w: Week, current: Mapping[str, Session]) -> str:
    """What each cut of week w changed (the record, as cut), and for a session an override changed since, what it
    is now: an easy one, a rest day (removed), another date or size."""
    parts = []
    for key in sorted(w.acwr_ops, key=lambda k: (w.acwr_ops[k][3], k)):
        role, was, now, day = w.acwr_ops[key]
        what = f"{cs.names.get(role, role)} {day.isoformat()}"
        text = f"{what} dropped" if now <= 0 else f"{what} {cs.shown(was)} -> {cs.shown(now)} {cs.unit}"
        if now > 0:
            s = current.get(key)
            if s is None:
                text += " (now a rest day)"
            else:
                notes = []
                if s.role != role:
                    notes.append(a_an(cs.names.get(s.role, s.role)))
                if abs(cs.measure(s) - now) >= cs.same_within:
                    notes.append(f"{cs.shown(cs.measure(s))} {cs.unit}")
                if s.date != day:
                    notes.append(f"on {s.date.isoformat()}")
                if notes:
                    text += f" (now {' '.join(notes)})"
        parts.append(text)
    return ", ".join(parts)


def _acwr_cuts(cs: CapSport, weeks: Sequence[Week]) -> List[Dict[str, Any]]:
    """The acwr block's "cuts": per week the cap cut, its size before and after (in the sport's unit) and the first
    day and ratio it was cut for."""
    out = []
    for w in weeks:
        if not w.acwr_ops or w.acwr_first is None:
            continue
        taken = math.fsum(op[1] - op[2] for op in w.acwr_ops.values())
        out.append(
            {
                "week": w.number,
                f"from_{cs.unit}": cs.shown(w.acwr_from[0]),
                f"to_{cs.unit}": cs.shown(w.acwr_from[0] - taken),
                "date": w.acwr_first[0].isoformat(),
                "ratio": round(w.acwr_first[1], 2),
            }
        )
    return out


def acwr_held(
    weeks: Sequence[Week], ctx: Context, cs: Optional[CapSport] = None
) -> Tuple[List[Tuple[dt.date, float, Week]], List[str]]:
    """([(day, ratio, owner)] of the days the cap acts on that stay above the limit with no cut left (held),
    [problems]: such days that still have a cut). Nothing while the ratio is not enforced. Every sport's planner
    (cs: its part of the cap; the runs' by default)."""
    model = ctx.load
    if model is None or not model.enforced:
        return [], []
    cs = cs or run_cap(ctx)
    limit = float(ctx.rules["acwr"]["max"])
    held, bad = [], []
    for d, r, owner in acwr_cap_days(weeks, ctx):
        if r <= limit + 1e-9:
            continue
        if cap_cuts(cs, owner, ctx, d, not cs.built()):
            bad.append(f"{d.isoformat()}: ratio {round(r, 2)}")
        else:
            held.append((d, r, owner))
    return held, bad


def has_race(rules: Mapping[str, Any]) -> bool:
    """The plan built under `rules` has a race (False: a fitness plan, whose rules carry "fitness",
    plan_fitness.fitness_rules; a race plan's never do). For the texts: a fitness plan's warnings name no race, B
    race or B window."""
    return "fitness" not in rules


def acwr_unplanned_warning(
    over: Sequence[Tuple[dt.date, float]], acted: Iterable[dt.date], limit: Any, sessions: str, race: bool = True
) -> Optional[Dict[str, Any]]:
    """The warning acwr_unplanned for the days over the limit that the cap does not act on (no planned session
    in the 7 days ending on them: what is not the plan's own sessions takes the ratio there, the recorded load,
    the Garmin calendar's sessions or a B race's modelled load, and no cut of the plan lowers it), or None. Live
    test A17: a swim plan's acwr gave days_over 2 with no held day and no warning, as acwr_floor names only the
    days the cap acts on. 1.2.0 final review V2-1: the text said "the recorded load alone" of future days whose
    load comes from calendar sessions or a B race. race False (a fitness plan): no B race is named."""
    seen = set(acted)
    days = [(d, r) for d, r in over if d not in seen]
    if not days:
        return None
    return {
        "id": "acwr_unplanned",
        "dates": [d.isoformat() for d, _r in days],
        "detail": f"the planned acute:chronic ratio passes {limit} on {len(days)} day(s) with no planned "
        f"{sessions} in the 7 days ending on them: the recorded load"
        + (
            ", the Garmin calendar's sessions or a B race's modelled load take"
            if race
            else " or the Garmin calendar's sessions take"
        )
        + " it there and no cut of the plan lowers it: "
        + ", ".join(f"{d.isoformat()} ({round(r, 2)})" for d, r in days),
    }


def acwr_edited_warning(
    over: Sequence[Tuple[dt.date, float]],
    cap_days: Sequence[Tuple[dt.date, float, Any]],
    limit: Any,
    ctx: Context,
    sessions: str,
) -> Optional[Dict[str, Any]]:
    """The warning acwr_edited for the days over the limit on the plan as it is that the cap acts on and counts
    at or under it (item 12: the cap counts the sessions a reduce-only edit changed or removed as they were
    built, and a session made smaller lowers the chronic load of the days after it), or None. Owner's second live
    test (F2): such days were in days_over but neither held nor warned (without the edits every such day was
    held)."""
    if not (ctx.cap_as or ctx.cap_ghosts):
        return None
    as_cap = {d: r for d, r, _o in cap_days}
    days = [(d, r, as_cap[d]) for d, r in over if d in as_cap and as_cap[d] <= float(limit) + 1e-9]
    if not days:
        return None
    return {
        "id": "acwr_edited",
        "dates": [d.isoformat() for d, _r, _c in days],
        "detail": f"the planned acute:chronic ratio passes {limit} on {len(days)} day(s) only after your edits "
        f"that ease or rest {sessions}s: the cap counts those {sessions}s as they were built (a "
        f"smaller {sessions} lowers the chronic load of the days after it, so the ratio rises), and "
        f"there each day is at or under {limit}, so nothing is cut for it: "
        + ", ".join(f"{d.isoformat()} ({round(r, 2)}; {round(c, 2)} as built)" for d, r, c in days),
    }


def cap_answer(
    cs: CapSport, weeks: Sequence[Week], ctx: Context, floor_detail: Callable[[Week, List[Tuple[dt.date, float]]], str]
) -> Dict[str, Any]:
    """The answer's "acwr" block, for every sport's planner: whether item 12 is enforced and why not, the model's
    numbers, the checks against Garmin, the B races' modelled load, the cuts (in the sport's unit), the highest
    planned ratio (every day after today and before the A race), the highest ratio on the days the cap acts on
    (cap_max) and the days held above it. Adds the acwr_cut (what each cut changed), acwr_unplanned, acwr_edited,
    acwr_floor (its text the sport's floor_detail(week, [(day, ratio)])), acwr_not_enforced, acwr_marginal and
    acwr_high warnings."""
    model = ctx.load
    a = ctx.rules["acwr"]
    rules_echo = {k: a[k] for k in sorted(a)}
    if model is None:  # pragma: no cover - every planner builds one
        return {"enforced": False, "rules": rules_echo}
    loads = day_loads(weeks, ctx)
    top: Optional[Tuple[float, dt.date]] = None
    over: List[dt.date] = []
    over_r: List[Tuple[dt.date, float]] = []
    for w in weeks:
        for d in _report_days(w, ctx):
            r = acwr_on(d, loads, ctx.rules)
            if r is None:
                continue
            if top is None or r > top[0] + 1e-12:
                top = (r, d)
            if r > float(a["max"]) + 1e-9:
                over.append(d)
                over_r.append((d, r))
    cuts = _acwr_cuts(cs, weeks)
    model.cuts = cuts
    current = {s.key: s for w in weeks for s in w.sessions if s.sport == cs.sport}
    u = cs.unit
    for w, c in zip((w for w in weeks if w.acwr_ops and w.acwr_first is not None), cuts):
        ctx.warnings.append(
            {
                "id": "acwr_cut",
                "dates": [w.start.isoformat()],
                "detail": f"{cs.noun} cut from {c['from_' + u]} to {c['to_' + u]} {u} "
                f"({_cut_text(cs, w, current)}): the planned acute:chronic ratio reached "
                f"{c['ratio']} on {c['date']} (limit {a['max']})",
            }
        )
    cap_top: Optional[Tuple[float, dt.date]] = None
    held: List[Tuple[dt.date, float, Week]] = []
    if model.enforced:
        cap_days = acwr_cap_days(weeks, ctx)
        for d, r, _o in cap_days:
            if cap_top is None or r > cap_top[0] + 1e-12:
                cap_top = (r, d)
        unplanned = acwr_unplanned_warning(
            over_r, (d for d, _r, _o in cap_days), a["max"], cs.session_noun, has_race(ctx.rules)
        )
        if unplanned is not None:
            ctx.warnings.append(unplanned)
        edited = acwr_edited_warning(over_r, cap_days, a["max"], ctx, cs.session_noun)
        if edited is not None:
            ctx.warnings.append(edited)
        held, _bad = acwr_held(weeks, ctx, cs)
        for w in weeks:
            days = [(d, r) for d, r, owner in held if owner is w]
            if days:
                ctx.warnings.append(
                    {
                        "id": "acwr_floor",
                        "dates": [d.isoformat() for d, _r in days],
                        "detail": floor_detail(w, days)
                        + acwr_calendar_clause(
                            (f for fs in ctx.fixed.values() for f in fs), (d for d, _r in days), int(a["acute_days"])
                        ),
                    }
                )
    else:
        ctx.warnings.append({"id": "acwr_not_enforced", "dates": [], "detail": str(model.reason)})
    gap = model.deciding_gap
    if gap is not None and abs(gap - float(a["track_tolerance"])) <= float(a["marginal_band"]) + 1e-9:
        ctx.warnings.append(
            {
                "id": "acwr_marginal",
                "dates": [],
                "detail": f"the cap is {'enforced' if model.enforced else 'not enforced'} by a small "
                f"margin: the deciding check's gap between the model's and Garmin's ratio is "
                f"{round(gap, 3)} against the {a['track_tolerance']} tolerance (acwr.checks, "
                f"signed_gap: model minus Garmin), so a small change in Garmin's numbers can "
                f"switch the cap {'off' if model.enforced else 'on'} and change the plan",
            }
        )
    if not model.enforced and over:
        ctx.warnings.append(
            {
                "id": "acwr_high",
                "dates": [d.isoformat() for d in over],
                "detail": f"the planned acute:chronic ratio passes {a['max']} on {len(over)} "
                f"days (up to {round(top[0], 2) if top else None}); not enforced",
            }
        )
    return {
        "enforced": model.enforced,
        "reason": model.reason,
        "rules": rules_echo,
        "load_per_min": {k: round(v, 3) for k, v in model.lpm.items()},
        "checks": model.checks,
        "b_races": b_race_loads(ctx.windows, model, ctx.rules),
        "cuts": cuts,
        "planned_max": {"ratio": round(top[0], 2), "date": top[1].isoformat()} if top else None,
        "days_over": len(over),
        "cap_max": {"ratio": round(cap_top[0], 2), "date": cap_top[1].isoformat()} if cap_top else None,
        "held": [{"date": d.isoformat(), "ratio": round(r, 2)} for d, r, _o in held],
    }


def acwr_answer(weeks: Sequence[Week], ctx: Context) -> Dict[str, Any]:
    """The run plan's "acwr" block (cap_answer with the runs' cuts and acwr_floor text)."""
    a = ctx.rules["acwr"]

    def floor_detail(w: Week, days: List[Tuple[dt.date, float]]) -> str:
        # the reason per day, days with the same reason together
        groups: List[Tuple[List[Tuple[dt.date, float]], str]] = []
        for d, r in days:
            why = _held_cause(weeks, ctx, d, w)
            if groups and groups[-1][1] == why:
                groups[-1][0].append((d, r))
            else:
                groups.append(([(d, r)], why))
        text = " | ".join(", ".join(f"{d.isoformat()} ({round(r, 2)})" for d, r in g) + f": {why}" for g, why in groups)
        return (
            f"the planned acute:chronic ratio stays above {a['max']} (up to {round(max(r for _d, r in days), 2)}) "
            f"with nothing of week {w.number} left to cut for it (quality at its fewest reps, easy runs at the "
            f"minimum, a long run not under the last normal week's, one easy run and the week's first run kept, "
            f"80% of the time easy, the week not under {a['min_keep_of_target']} x its target): {text}"
        )

    return cap_answer(run_cap(ctx), weeks, ctx, floor_detail)


def _held_cause(weeks: Sequence[Week], ctx: Context, day: dt.date, owner: Week) -> str:
    """Why one held day stays above the limit, from its 7-day load as the cap counts it: the runs of earlier weeks
    already planned in it (only the owner week is cut for a day), a B race in it, and the owner week's runs in
    it, every one at its floor."""
    names = RUN_NAMES
    lo = day - dt.timedelta(days=int(ctx.rules["acwr"]["acute_days"]) - 1)
    capped = _cap_sessions(weeks, ctx)
    view = [(w, s) for w, s, _c in capped if lo <= s.date <= day and s.date > ctx.snapshot.today]
    total = sum(v for d, v in _loads_of((s for _w, s, _c in capped), ctx).items() if lo <= d <= day)

    def share(load: float) -> str:
        return f"{round(100.0 * load / total)}%" if total > 0 else "part"

    def runs(items: Iterable[Session]) -> str:
        return ", ".join(f"{names.get(s.role, s.role)} {s.date.isoformat()} {km(s.distance)} km" for s in items)

    earlier = sorted((s for w, s in view if s.counts and w.start < owner.start), key=lambda x: x.date)
    races = sorted((s for _w, s in view if s.role == "b_race"), key=lambda x: x.date)
    mine = sorted((s for w, s in view if s.counts and w is owner), key=lambda x: x.date)
    parts = []
    if earlier:
        parts.append(
            f"{share(sum(session_load(s, ctx) for s in earlier))} of its 7-day load is runs already "
            f"planned in an earlier week, not cut for a later day ({runs(earlier)})"
        )
    for s in races:
        parts.append(
            f"{share(session_load(s, ctx))} is the B race on {s.date.isoformat()} (modelled load "
            f"{int(round(session_load(s, ctx)))}), not cut"
        )
    if mine:
        parts.append(f"week {owner.number}'s runs in it have no cut left ({runs(mine)})")
    return "; ".join(parts)


def reenforce_acwr(weeks: Sequence[Week], ctx: Context) -> None:
    """After an override that moves a session: cut the weeks again, in order, where the edit pushed the
    planned ratio up. Only ever cuts."""
    for w in weeks:
        enforce_acwr(w, ctx)


def b_race_loads(windows: Sequence[BWindow], model: "LoadModel", rules: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """v4 (step E): the acwr block's "b_races" (each B race's estimated minutes and load)."""
    rate = model.lpm.get("all")
    out = []
    for bw in windows:
        mins = b_race_minutes(bw.race, model, rules)
        out.append(
            {
                "date": bw.race.date.isoformat(),
                "kind": bw.race.kind,
                "minutes": int(round(mins)),
                "load": int(round(mins * rate)) if rate is not None else None,
            }
        )
    return out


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
