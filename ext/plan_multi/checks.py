"""What a multisport plan said, and its invariants: the quality and long warnings and multi_invariants."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import plan_bike as pb
import plan_engine as pe
import plan_ride as pr
import plan_sport_overrides as pso
import plan_sports
import plan_swim
import plan_tri

from plan_multi.rules import MULTI_RULES, QUALITY_FIELDS, QUALITY_NOUN, QUALITY_OF, SPORT_ORDER
from plan_multi.planners import BikePlanner, RunPlanner, SwimPlanner
from plan_multi.cap import MultiPlan
from plan_multi.weeks import tri_long_limit


QUALITY_GONE_WARNINGS = {
    "run": frozenset(
        {
            "quality_too_small",
            "brick_run_quality",
            "q1_dropped",
            "q2_dropped",
            "q1_to_strides",
            "quality_dropped",
            "quality_dropped_easy_share",
        }
    ),
    "bike": frozenset({"quality_too_small", "quality_dropped"}),
    "swim": frozenset({"swim_quality_dropped", "swim_quality_downgraded", "volume_capped"}),
}


def _says_quality_gone(x: Mapping[str, Any], sport: str) -> bool:
    """Warning x says why a week has no `sport` quality session (quality_said): the sport's own ids (the run's and
    the rides' quality_too_small and quality_dropped told apart by their text), quality_reduced naming the sport, the load cap."""
    wid, detail = str(x.get("id")), str(x.get("detail"))
    if wid in ("acwr_cut", "acwr_floor") or (wid == "quality_reduced" and f" {sport} " in detail):
        return True
    if wid == "calendar_volume":  # C1: the calendar's sessions of the sport leave the week too small for it
        return detail.startswith(f"the {pe.CALENDAR_NOUN[sport]}") and (
            "places no" in detail or "too small" in detail or "they leave" in detail
        )
    if wid not in QUALITY_GONE_WARNINGS[sport]:
        return False
    if wid in ("quality_too_small", "quality_dropped"):
        return ("ride" in detail) == (sport == "bike")
    if wid == "volume_capped":  # a week without swims (plan_swim.fill_week), not swims held at a cap
        return "no swim this week" in detail
    return True


def _edited_days(mp: MultiPlan, sport: str) -> Set[dt.date]:
    """The days an applied rest or easy override (the athlete's own edit, in overrides.applied) took `sport`'s
    session of: the override's sport, or every sport when it names none; and the days of a week an applied
    cap_week_km of `sport` capped."""
    out: Set[dt.date] = set()
    for o in mp.applied_overrides:
        if o.kind == "cap_week_km" and o.week_start is not None:
            # a week the athlete capped (km for the runs, minutes for the rides, m for the swims) may hold no
            # quality session of that sport: the edit says why (a sprint's run week capped at 3.4 km had none)
            if sport in override_sports(mp, o)[0]:
                out |= {o.week_start + dt.timedelta(days=k) for k in range(7)}
            continue
        if o.kind not in ("rest", "easy") or o.sport not in (None, sport):
            continue
        day = o.date
        if day is None and len(o.key) >= 8 and o.key[:8].isdigit():
            day = dt.date(int(o.key[:4]), int(o.key[4:6]), int(o.key[6:8]))
        if day is not None:
            out.add(day)
    return out


def quality_said(mp: MultiPlan, merged: Sequence[pe.Week], warnings: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """The plan-wide rule quality_said (1.2.0 app test): a normal build or peak week without a quality session of
    a sport the plan gives quality sessions to is said: a warning dated in the week (QUALITY_GONE_WARNINGS), the
    layout's brick week or reduced week, a hard calendar session of that sport or a B race in the week. A
    triathlon's brick weeks lost their run quality with no word before. A week where an applied rest or easy
    override took a session of the sport is said by that override (overrides.applied)."""
    layout = mp.layout
    problems: List[str] = []
    for sport in SPORT_ORDER:
        if sport not in mp.planners:
            continue
        roles = QUALITY_OF[sport]
        edited = _edited_days(mp, sport)
        said = {str(d) for x in warnings if _says_quality_gone(x, sport) for d in x.get("dates") or []}
        if not any(s.sport == sport and s.role in roles for w in merged for s in w.sessions):
            continue  # no quality asked of the sport (bike_quality 0, a sport left easy)
        for w in merged:
            own = layout.week_of(sport, w)  # the sport's own grid week (its B weeks)
            if w.history or own.kind != "normal" or own.phase not in ("build", "peak"):
                continue
            if any(s.sport == sport and s.role in roles for s in w.sessions):
                continue
            days = [d.isoformat() for d in w.days()]
            if (
                any(d in said for d in days)
                or (sport == "run" and w.start.isoformat() in layout.brick_weeks)
                or any(d in layout.reduced.get(sport, ()) for d in days)
                or any(d in layout.blocked_reduced.get(sport, ()) for d in days)
                or any(d in layout.blocked_out_reduced.get(sport, ()) for d in days)
                or any(d in edited for d in w.days())
                or any(
                    f.sport == sport and f.hard and not f.own for d in w.days() for f in mp.snap.fixed if f.date == d
                )
                or any(b.date in w.days() for b in mp.inputs.b_races)
            ):
                continue
            problems.append(f"week {w.number}: no {sport} quality session and no warning says why")
    return {"id": "quality_said", "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems}


def _long_min(sport: str, rules: Mapping[str, Any]) -> float:
    """The shortest long session a sport's planner places (its long target under it plans none, rule 3)."""
    if sport == "run":
        return float(rules["easy_min_km"]) * 1000.0
    if sport == "bike":
        return float(pb.RULES["easy_min_s"])
    return float(plan_swim.swim_rules(rules)["long_min_m"])


def _own_week(mp: MultiPlan, sport: str, start: dt.date) -> Optional[pe.Week]:
    return next((w for w in mp.planners[sport].weeks if w.start == start), None)


def _long_small(mp: MultiPlan, sport: str, w: pe.Week) -> bool:
    """A week of `sport` with no long session by its own rule 3 (pe.long_rule_small on the sport's own week)."""
    own = _own_week(mp, sport, w.start)
    return own is None or pe.long_rule_small(own, sport, _long_min(sport, mp.rules))


def _week_exempt(mp: MultiPlan, sport: str, w: pe.Week, edited: Set[dt.date]) -> bool:
    """A week whose missing long or quality session of `sport` its own facts say why: an edit of the athlete's
    (applied or given), a blocked date, a B race, a long or hard calendar session of the sport."""
    days = w.days()
    return (
        any(d in edited for d in days)
        or pe.edited_week(w, mp.inputs.overrides, sport)
        or any(d in mp.inputs.blocked_dates for d in days)
        or any(b.date in days for b in mp.inputs.b_races)
        or any(
            f.sport == sport and (f.long or f.hard) and not f.own for f in mp.snap.fixed if w.start <= f.date <= w.end
        )
    )


def multi_long_said(mp: MultiPlan, merged: Sequence[pe.Week], warnings: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """long_said (pe.long_said) over every sport of a multisport plan: a normal or deload week (on the sport's own
    grid) of a sport with long sessions holds one, or a warning dated in the week says why. A sport the layout
    plans no long session for (a sprint's swim) has none to say; a week the layout dropped the long session of
    says so in its long_dropped warning; a B race, a blocked date, a long or hard calendar session of the sport
    and the athlete's edits of the week say why too."""
    problems: List[str] = []
    for sport in SPORT_ORDER:
        if sport not in mp.planners or sport in mp.layout.no_long:
            continue
        edited = _edited_days(mp, sport)

        def kind_of(w: pe.Week, sport: str = sport) -> str:
            return mp.layout.week_of(sport, w).kind

        def small(w: pe.Week, sport: str = sport) -> bool:
            return _long_small(mp, sport, w)

        def exempt(w: pe.Week, sport: str = sport, edited: Set[dt.date] = edited) -> bool:
            return _week_exempt(mp, sport, w, edited)

        res = pe.long_said(
            [w for w in merged if w.kind != "week0"], warnings, sport, kind_of=kind_of, small=small, exempt=exempt
        )
        problems += [f"{sport}: {x}" for x in res["problems"]]
    return {"id": "long_said", "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems}


def _hard_quality_of(s: pe.Session) -> bool:
    """A session that fills a quality slot of the layout: a hard quality run (not strides), a quality ride, a
    threshold or interval swim (not a technique swim)."""
    if s.sport == "run":
        return s.role in QUALITY_OF["run"] and pe.hard_quality(s.role) and not s.key.endswith("-brick")
    return s.role in QUALITY_OF.get(s.sport, frozenset())


def slot_unused(mp: MultiPlan, merged: Sequence[pe.Week], warnings: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """slot_unused (owner's Claude-app test, 5.1): every long or quality slot the week layout gives a sport in a
    normal or deload week (the sport's own grid) is filled by that sport's planner, or a warning dated in the week
    says why (pe.says_long_gone, _says_quality_gone). A half with rides kept two hard run days in a base week of
    one threshold run, so its long ride and quality ride had no day, and the run planner left the second day to
    an easy run: every check passed, as nothing placed broke a rule. A week too small for a long session by the
    sport's rule 3, a week whose quality swim is a technique swim (no slot needed) or no hard swim (soft_quality),
    and the facts _week_exempt names need no word. A rebuild's current week (open after today) is not checked."""
    lay = mp.layout
    problems: List[str] = []
    for sport in SPORT_ORDER:
        if sport not in mp.planners:
            continue
        edited = _edited_days(mp, sport)
        said_long = {d for x in warnings if pe.says_long_gone(x, sport) for d in x.get("dates") or []}
        said_q = {d for x in warnings if _says_quality_gone(x, sport) for d in x.get("dates") or []}
        for w in merged:
            layout = lay.layouts.get(w.start)
            if (
                layout is None
                or w.history
                or w.start <= lay.opens_after
                or lay.week_of(sport, w).kind not in ("normal", "deload")
            ):
                continue
            days = {d.isoformat() for d in w.days()}
            mine = [s for s in w.sessions if s.sport == sport and s.role not in ("race", "b_race")]
            exempt = _week_exempt(mp, sport, w, edited)
            if (
                sport in layout.long_days
                and sport not in lay.no_long
                and not any(s.role == "long" and not s.key.endswith("-brick") for s in mine)
                and not days & said_long
                and not exempt
                and not _long_small(mp, sport, w)
            ):
                problems.append(
                    f"week {w.number}: the layout's long {sport} slot holds no long {sport} session and "
                    f"no warning says why"
                )
            slots = len(layout.quality_days.get(sport, ()))
            got = sum(1 for s in mine if _hard_quality_of(s))
            if (
                got < slots
                and not days & said_q
                and not exempt
                and w.start not in lay.technique_weeks.get(sport, ())
                and w.start not in lay.soft_quality.get(sport, ())
            ):
                problems.append(
                    f"week {w.number}: {slots - got} of the layout's {slots} {sport} quality slot(s) "
                    f"hold no quality session and no warning says why"
                )
    return {"id": "slot_unused", "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems}


def long_short_of_race(mp: MultiPlan, merged: Sequence[pe.Week]) -> List[Dict[str, Any]]:
    """long_short_of_race (1.2.0 live test B4): in a triathlon, a sport whose longest long session of the normal
    weeks is under long_of_race_warn x what its leg needs (the ride: the leg's estimated duration, at most the
    preset's longest ride; the swim: the leg, at most the swim planner's longest swim; the run: the leg, at most
    the run planner's longest run) says so and what held it. A full whose longest swim was about half its 3.8 km
    leg said nothing before. A sport without long sessions by its rules (a sprint's swim) is not checked, nor a
    plan with no normal week left to plan (1.2.0 final review V2-5: a sprint 10 days out, week 0 and the race
    week, said its longest sessions were "none" and blamed the long-session share and the weekly caps; the
    feasibility's weeks check says what is short there)."""
    if mp.preset is None or not any(w.kind == "normal" and not w.history for w in merged):
        return []
    out: List[Dict[str, Any]] = []

    def peak_long(sport: str) -> float:
        return max(
            (
                pb.ride_seconds(s) if sport == "bike" else float(s.distance)
                for w in merged
                if w.kind == "normal" and not w.history
                for s in w.sessions
                if s.sport == sport and s.role == "long"
            ),
            default=0.0,
        )

    def say(sport: str, have: str, limit: str, why: str) -> None:
        out.append(
            {
                "id": "long_short_of_race",
                "dates": [],
                "detail": (f"the plan's longest {sport} session ({have}) is under {limit}: {why}"),
            }
        )

    bike_p, swim_p, run_p = mp.planners.get("bike"), mp.planners.get("swim"), mp.planners.get("run")
    # 5d (owner's Claude-app test): each sport's limit is the one its feasibility long check reads (tri_long_limit)
    if isinstance(bike_p, BikePlanner):
        bp = bike_p.bp
        lim = tri_long_limit(mp, "bike")
        have = peak_long("bike")
        if lim is not None and have < lim[0] - pr.EPS_S:
            say(
                "bike",
                f"{pb.minutes(have)} min" if have else "none",
                lim[1],
                (
                    f"a long ride is at most {float(pb.RULES['long_event_share']):g} of its week, and the weekly ride "
                    f"time at most {pb.minutes(bp.ceiling)} min ({bp.ceiling_note or 'your ride history'})"
                ),
            )
    if isinstance(swim_p, SwimPlanner) and "swim" not in mp.layout.no_long:
        start = swim_p.parts.start
        sr = plan_swim.swim_rules(mp.rules)
        lim = tri_long_limit(mp, "swim")
        have = peak_long("swim")
        if lim is not None and have < lim[0] - 1.0:
            say(
                "swim",
                f"{int(have)} m" if have else "none",
                lim[1],
                (
                    f"a long swim is at most {float(sr['long_share']):g} of its week or your longest recent swim "
                    f"({int(start.longest)} m), and the weekly swim volume at most {int(start.ceiling)} m"
                    + (f" ({mp.layout.ceiling_notes['swim']})" if "swim" in mp.layout.ceiling_notes else "")
                ),
            )
    if isinstance(run_p, RunPlanner):
        ctx = run_p.run_ctx
        lim = tri_long_limit(mp, "run")
        have = peak_long("run")
        ceiling, _biggest = pe.plan_ceiling(ctx)
        if lim is not None and have < lim[0] - 1.0:
            # C4 (1.2.2): the cap that holds a triathlon's long run is max(long_share, tri_long_share_max) x the
            # week (pe.long_room), over the history floor too; the text named long_share "or your longest recent
            # run", a run the plan's long runs never get near
            share = (
                f"{max(ctx.inputs.long_share, ctx.long_share_max):g} of its week"
                if ctx.long_share_max is not None
                else f"{ctx.inputs.long_share:g} of its week or your longest recent run ({pe.km(ctx.longest)} km)"
            )
            say(
                "run",
                f"{pe.km(have)} km" if have else "none",
                lim[1],
                (
                    f"a long run is at most {share}, and the weekly km at most {pe.km(ceiling)} km"
                    + (f" ({mp.layout.ceiling_notes['run']})" if "run" in mp.layout.ceiling_notes else "")
                ),
            )
    return out


# the warnings that say a week was too small for a sport's quality session (quality_not_kept)
QUALITY_SIZE_WARNINGS = {
    "run": frozenset({"quality_too_small", "quality_dropped", "quality_dropped_easy_share", "q1_to_strides"}),
    "bike": frozenset({"quality_too_small", "quality_dropped"}),
    "swim": frozenset({"swim_quality_downgraded", "swim_quality_dropped"}),
}


# why a week planned fewer quality sessions (quality_not_kept), in this order, from the week's own warnings
QUALITY_WHY = (
    ("small", "is too small for the session"),
    ("open_day", "has no open day for it"),
    ("easy_share", "would have under 80% of its time easy with it"),
    ("hard_apart", "keeps its hard days apart"),
)


def _quality_why(x: Mapping[str, Any]) -> str:
    """The reason warning x gives for a quality session a week does not hold (a key of QUALITY_WHY). App test
    6i: quality_not_kept said "too small" for every week, beside swim weeks whose warning said "no open swim day"."""
    wid, detail = str(x.get("id")), str(x.get("detail"))
    if (wid == "swim_quality_dropped" and "no open swim day" in detail) or (
        wid == "quality_dropped" and "on the week layout's day" in detail
    ):
        return "open_day"
    if wid == "quality_dropped_easy_share" or (wid == "quality_dropped" and "easy" in detail):
        return "easy_share"
    if wid == "q1_to_strides":
        return "hard_apart"
    return "small"


def quality_not_kept(
    mp: MultiPlan, merged: Sequence[pe.Week], warnings: Sequence[Mapping[str, Any]]
) -> List[Dict[str, Any]]:
    """quality_not_kept (1.2.0 live test B3): a quality count the athlete gave (quality_given) is kept by the
    week layout, but each sport's planner may still find a week too small for the session (a ride's
    quality_too_small, a swim's dose cap). Each week said so, but nothing said that the count given was not what
    the plan delivers. One warning per sport given, naming the normal weeks that plan fewer of its quality
    sessions than the layout gave them because of such a size rule."""
    out: List[Dict[str, Any]] = []
    for sport in SPORT_ORDER:
        if sport not in mp.inputs.quality_given or sport not in mp.planners:
            continue
        roles = QUALITY_OF[sport]
        sized: Dict[str, Set[str]] = {}
        for x in warnings:
            if str(x.get("id")) in QUALITY_SIZE_WARNINGS[sport] and _says_quality_gone(x, sport):
                for d in x.get("dates") or []:
                    sized.setdefault(str(d), set()).add(_quality_why(x))
        normal = 0
        weeks: List[str] = []
        why: Set[str] = set()
        for w in merged:
            if w.history or mp.layout.week_of(sport, w).kind != "normal":
                continue
            capped = mp.layout.size_capped.get(sport, {}).get(w.start)
            slots = max(int(mp.layout.week_quality.get(w.start, {}).get(sport, 0)), int(capped or 0))
            if not slots:
                continue
            normal += 1
            got = sum(1 for s in w.sessions if s.sport == sport and s.role in roles)
            said: Set[str] = set().union(*(sized.get(d.isoformat(), set()) for d in w.days()))
            if got < slots and (capped is not None or said):
                weeks.append(w.start.isoformat())
                why |= said | ({"small"} if capped is not None else set())
        if not weeks:
            continue
        n = int(mp.layout.quality.get(sport, 0))
        out.append(
            {
                "id": "quality_not_kept",
                "dates": weeks,
                "detail": (
                    f"{QUALITY_FIELDS[sport]} {n} was given, but {len(weeks)} of {normal} normal weeks plan fewer "
                    f"{QUALITY_NOUN[sport]}: the week "
                    + " or ".join(text for key, text in QUALITY_WHY if key in why)
                    + f" (the {sport} warnings of those weeks say which)"
                    + ("; no normal week keeps it" if len(weeks) == normal else "")
                ),
            }
        )
    return out


def _run_km(s: pe.Session) -> float:
    return pe.km(s.distance)


_LONG_SHOWN = {"run": _run_km, pb.SPORT: pr._ride_min}


def hard_days_in_a_row(mp: MultiPlan, merged: Sequence[pe.Week]) -> Dict[str, Any]:
    """hard_days_in_a_row (owner's Claude-app test, D-hard): no more than MULTI_RULES max_hard_days_in_a_row days
    in a row hold a hard or long session of any sport (a planned one, a brick, a hard or long calendar session,
    the race, a B race), unless the layout found none without such a run there (MultiLayout.hard_relaxed, said
    in the warning hard_days_relaxed). A run of calendar days alone is not the plan's: one counts when it holds
    a planned hard session. Among the plan-wide rules, so an override that makes such a run is refused."""
    limit = int(MULTI_RULES["max_hard_days_in_a_row"])
    planned = [s for w in merged for s in w.sessions if not s.history and s.role not in ("race", "b_race")]
    mine = {s.date for s in planned if s.hard_or_long or s.key.endswith("-brick")}
    hard = set(mine) | {f.date for f in mp.snap.fixed if not f.own and (f.hard or f.long)}
    hard |= {mp.inputs.race_date} | {bw.race.date for bw in mp.windows}
    said = {d.isoformat() for r in mp.layout.hard_relaxed for d in r}
    if not mine:
        return {"id": "hard_days_in_a_row", "ok": True, "detail": "", "problems": []}
    first = min(hard)
    problems = [
        f"{(first + dt.timedelta(days=a)).isoformat()} to {(first + dt.timedelta(days=b)).isoformat()}: "
        f"{b - a + 1} hard days in a row"
        for a, b in plan_tri.hard_runs([(d - first).days for d in hard], [(d - first).days for d in mine], limit)
        if not all((first + dt.timedelta(days=k)).isoformat() in said for k in range(a, b + 1))
    ]
    return {"id": "hard_days_in_a_row", "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems}


UNIT_SPORT: Tuple[Tuple[str, str], ...] = (("km", "run"), ("minutes", "bike"), ("m", "swim"))


def _sessions_on(mp: MultiPlan, day: dt.date) -> List[Tuple[str, pe.Session]]:
    return [(sport, s) for sport, _w, s in mp.all_sessions() if s.date == day and not s.history]


def override_sports(mp: MultiPlan, o: pe.Override) -> Tuple[List[str], Optional[pso.Refusal]]:
    """The sports override `o` edits in multisport plan mp, or why it is refused before any edit."""
    planned = [s for s in SPORT_ORDER if s in mp.planners]
    names = ", ".join(planned)
    if o.sport is not None:
        if o.sport not in mp.planners:
            return [], ("not_for_sport", o.sport, names)
        return [o.sport], None
    if o.key:
        slot = plan_sports.key_slot(o.key)
        if slot == "brick":
            return [], ("brick_session", o.key, "a brick's run goes with its ride: rest {date} rests both")
        races = {mp.inputs.race_date.strftime("%Y%m%d") + "-race"} | {
            b.date.strftime("%Y%m%d") + "-b" for b in mp.inputs.b_races
        }
        if o.key in races:  # live test A13: the race's own key is no unknown session
            return [], (pe.RACE_SESSION_RULE, o.key, pe.RACE_SESSION_LIMIT)
        sport = plan_sports.SLOT_SPORT.get(slot)
        if sport is None or sport not in mp.planners:
            return [], ("unknown_session", o.key, f"a session key of this plan ({names})")
        return [sport], None
    race_days = {mp.inputs.race_date} | {b.date for b in mp.inputs.b_races}
    for day in (
        [o.date] if o.kind in ("easy", "cap_km", "cap_long", "rest") else [o.date, o.date_b] if o.kind == "swap" else []
    ):
        if day in race_days and not any(s.role not in ("race", "b_race") for _sport, s in _sessions_on(mp, day)):
            # 1.2.0 final review V2-2: a day that holds the A race or a B race and no other session of the plan is
            # the race's day (race_session), as in a plan of one sport, not an unknown session. App test 6h: a
            # rest or a swap there too (it was refused no_session_that_day, "run, bike, swim", beside the race)
            return [], (pe.RACE_SESSION_RULE, day.isoformat(), pe.RACE_SESSION_LIMIT)
    units = [sport for name, sport in UNIT_SPORT if getattr(o, name) is not None]
    if units:
        return ([units[0]], None) if units[0] in mp.planners else ([], ("not_for_sport", units[0], names))
    if o.kind == "long_run_day":
        return (["run"], None) if "run" in mp.planners else ([], ("sport_required", None, names))
    if o.kind in ("rest", "swap"):
        days = [d for d in (o.date, o.date_b) if d is not None]
        if not days or (o.kind == "swap" and (len(days) < 2 or o.date == o.date_b)):
            return planned[:1], None  # its planner refuses it (date_required, two_dates_required)
        busy = {sport for d in days for sport, _s in _sessions_on(mp, d)}
        sports = [s for s in planned if s in busy]
        if not sports and not any(b.date in days for b in mp.bricks):
            return [], (
                ("no_session_that_day", days[0].isoformat(), names)
                if o.kind == "rest"
                else ("nothing_to_swap", None, None)
            )
        return sports, None
    if o.kind in ("easy", "cap_km", "cap_long") and o.date is not None:
        here = [(sport, s) for sport, s in _sessions_on(mp, o.date) if s.role not in ("race", "b_race")]
        if not here:
            return [], ("unknown_session", o.date.isoformat(), f"a day with a session of this plan ({names})")
        if o.kind == "easy":
            hits = sorted({sport for sport, s in here if s.hard_or_long})
        elif o.kind == "cap_long":
            hits = sorted({sport for sport, s in here if s.role == "long"})
        else:
            hits = []
        if len(hits) == 1:
            return hits, None
        if len({sport for sport, _s in here}) == 1:
            return [here[0][0]], None
        return [], (
            "sport_required",
            o.date.isoformat(),
            f"the sport of the session ({', '.join(sorted({sport for sport, _s in here}))} that day)",
        )
    if o.kind == "cap_week_km":
        return [], ("sport_required", None, "sport, or km (runs), minutes (rides) or m (swims)")
    return [], ("unknown_session", o.key or None, f"a session key of this plan ({names})")
