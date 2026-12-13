"""The swim planner's load cap (rule 12): the planned load and the cuts that keep it under the cap."""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import plan_engine as pe

from plan_swim.rules import EASY_SWIMS, QUALITY_SWIMS, SPORT, swim_rules
from plan_swim.pool import setup_of_ctx
from plan_swim.sessions import _st, _units, build_session, make_swim, swim_seconds
from plan_swim.week_notes import _hard_share_ok


# --- the load cap (rule 12) -------------------------------------------------------------------------------------


def session_load(s: pe.Session, ctx: pe.Context) -> float:
    """A planned swim's load: its estimated minutes x the swim load per minute (else the all-sport one)."""
    model = ctx.load
    if model is None or not s.counts or ctx.swim is None:
        return 0.0
    rate = model.lpm.get(SPORT, model.lpm.get("all"))
    if rate is None:
        return 0.0
    return swim_seconds(s, ctx.swim, ctx.rules) / 60.0 * rate


def load_model(snap: pe.Snapshot, ctx: pe.Context) -> pe.LoadModel:
    """plan_engine's load model with the swim's own condition: enforced while it tracks Garmin's ratio on enough
    check days and there is a swim (else all-sport) load per minute."""
    model = pe.load_model(snap, ctx)
    a = ctx.rules["acwr"]
    tol, need = float(a["track_tolerance"]), int(a["min_checks"])
    exact = []
    for g in sorted(snap.garmin_load, key=lambda x: x.date, reverse=True):
        m, garmin = pe.acwr_on(g.date, model.actual, ctx.rules), pe._ratio(g.acute, g.chronic)
        if m is not None and garmin is not None:
            exact.append(abs(m - garmin))
    close = sum(1 for gap in exact if gap <= tol + 1e-9)
    reason: Optional[str] = None
    if SPORT not in model.lpm and "all" not in model.lpm:
        reason = "no recorded activity with a Garmin training load, so planned swims have no load"
    elif len(model.checks) < need:
        reason = (
            f"Garmin's acute and chronic load were read on {len(model.checks)} of the check days (at least "
            f"{need} needed), so the model could not be compared with Garmin's"
        )
    elif close < need:
        reason = (
            f"the model is within {tol} of Garmin's ratio on {close} of {len(model.checks)} check days (at "
            f"least {need} needed), so the planned ratio is only reported"
        )
    has_rate = SPORT in model.lpm or "all" in model.lpm
    deciding = sorted(exact)[need - 1] if has_rate and len(exact) >= need else None
    return dataclasses.replace(model, enforced=reason is None, reason=reason, deciding_gap=deciding)


def long_floor(w: pe.Week, s: pe.Session, rules: Mapping[str, Any]) -> float:
    """The shortest a load-cap cut takes a long swim: min_keep_of_target x it as built, long_min_m, in a normal
    week the last normal week's long swim, and (rule 1 of the swims) the week's other swims: the long swim stays
    the week's longest (a cut of the window may leave the week's other swims outside it as they were)."""
    sr = swim_rules(rules)
    low = max(
        float(rules["acwr"]["min_keep_of_target"]) * pe.cap_built(w, s, lambda x: float(x.distance)),
        float(sr["long_min_m"]),
    )
    if w.kind == "normal":
        low = max(low, float(w.volumes[SPORT].long_ref))
    return max(
        [low]
        + [float(x.distance) for x in w.sessions if x.sport == SPORT and x.counts and x is not s and x.role != "long"]
    )


def shorter_by(s: pe.Session, by: float, floor: float, ctx: pe.Context) -> Optional[pe.Session]:
    """Swim s (same role) about `by` metres shorter, not under `floor`; None when it is not at least 1 m shorter."""
    size = float(s.distance)
    new = build_session(s.date, s.role, max(floor, size - by), ctx, key=s.key)
    if new is None or float(new.distance) >= size - 1.0:
        return None
    return new


def _shorter(s: pe.Session, w: pe.Week, ctx: pe.Context, cut: float, long_ok: bool) -> Optional[pe.Session]:
    """Session s cut by about `cut` metres (an easy swim not under floor_m; a quality swim's easy part, else one rep
    fewer; the long swim, long_ok only, not under long_floor), or None."""
    sr = swim_rules(ctx.rules)
    if s.role in EASY_SWIMS:
        return shorter_by(s, cut, float(sr["floor_m"]), ctx)
    if s.role == "long" and long_ok:
        return shorter_by(s, cut, long_floor(w, s, ctx.rules), ctx)
    if s.role not in QUALITY_SWIMS:
        return None
    setup = setup_of_ctx(ctx)
    easy = [st for st in s.steps if st.kind == "interval" and st.band == "easy"]
    rep = next((st for st in s.steps if st.kind == "repeat"), None)
    if easy:
        left = max(0.0, _units(easy[0].value - cut, setup))
        steps = (
            tuple(st for st in s.steps if st is not easy[0])
            if left <= 0
            else tuple(_st("interval", left, setup, "easy") if st is easy[0] else st for st in s.steps)
        )
    elif rep is not None and rep.times - 1 >= int(sr[s.role]["reps"][0]):
        steps = tuple(dataclasses.replace(st, times=st.times - 1) if st is rep else st for st in s.steps)
    else:
        return None
    new = make_swim(s.date, s.role, steps, s.key)
    if new is None or new.distance >= s.distance - 1.0:
        return None
    return new


def cap_sport(ctx: pe.Context, built: bool = True) -> pe.CapSport:
    """The swims' part of plan_engine's load cap (built False: while the plan is built, the long swim may be cut)."""
    return pe.CapSport(
        sport=SPORT,
        unit="m",
        noun="swim metres",
        session_noun="swim",
        measure=lambda s: float(s.distance),
        shown=lambda m: int(round(m)),
        target=lambda w: float(w.volumes[SPORT].target),
        credit=lambda w: float(w.volumes[SPORT].cal_credit),
        rounded=lambda m: math.floor(m / 100.0 + 1e-9) * 100.0,
        shorter=lambda w, s, cut, long_ok: _shorter(s, w, ctx, cut, long_ok) if cut >= 100.0 else None,
        share_ok=lambda sessions: _hard_share_ok(sessions, ctx.rules),
        drop_roles=tuple(EASY_SWIMS),
        built=lambda: built,
        cut_step=float(ctx.rules["acwr"]["cut_step"]),
    )


def enforce(w: pe.Week, ctx: pe.Context, built: bool = False) -> None:
    """Rule 12 for week w's swims (plan_engine.enforce_cap); a week already over (history) is left as it is."""
    if w.history:
        w.acwr_held = False
        return
    pe.enforce_cap(cap_sport(ctx, built), w, ctx)


def acwr_answer(weeks: Sequence[pe.Week], ctx: pe.Context) -> Dict[str, Any]:
    """The answer's "acwr" block (plan_engine.cap_answer, cuts in metres) and its warnings."""
    a = ctx.rules["acwr"]

    def floor_detail(w: pe.Week, days: List[Tuple[dt.date, float]]) -> str:
        return (
            f"the planned acute:chronic ratio stays above {a['max']} (up to {round(max(r for _d, r in days), 2)}) "
            f"with nothing of week {w.number} left to cut for it (easy swims at "
            f"{int(swim_rules(ctx.rules)['floor_m'])} m, quality swims at their fewest reps, the long swim not "
            f"under the last normal week's, one easy swim and the week's first swim kept, the week not under "
            f"{a['min_keep_of_target']} x its target)"
        )

    return pe.cap_answer(cap_sport(ctx), weeks, ctx, floor_detail)
