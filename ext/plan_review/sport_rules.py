"""The rules A1-A8 on every sport's week (rides in minutes, swims in metres): review_sport_week, the A8 swap
and review_plan."""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import plan_engine as pe

from plan_review.rules import (
    ADVICE_PAIN,
    ADVICE_RETEST_SPORT,
    DONE,
    PARTIAL,
    Pct,
    REVIEW_RULES,
    REVIEW_RULES_VERSION,
    SPORT_EASY,
    SPORT_EPS,
    SPORT_FIELD,
    SPORT_NOUN,
    SPORT_QUALITY,
    SPORT_UNITS,
)
from plan_review.sessions import (
    Feedback,
    Health,
    Run,
    SportSession,
    _done_amount,
    _fmt_u,
    _mean,
    _round_u,
    amount_of,
    change_id,
    plan_sports_of,
    sessions_of,
    sport_sessions_of,
)
from plan_review.run_rules import _a2_signal, _a8_trigger, _change, _fmt, _health_metrics, _pain_evidence, review_week


@dataclasses.dataclass
class SportWeekFacts:
    start: dt.date
    sessions: List[SportSession]
    planned: float
    due: float
    done: float
    completion_pct: Optional[Pct]
    counts: Dict[str, int]
    long: Optional[SportSession]
    long_status: Optional[str]
    easy_rpe: Optional[float]


def sport_week_facts(
    sessions: Sequence[SportSession],
    start: dt.date,
    links: Mapping[str, Optional[str]],
    linked: Mapping[str, Optional[int]],
    acts: Mapping[int, Run],
    feedback: Mapping[str, Feedback],
    sport: str,
) -> SportWeekFacts:
    """week_facts for one sport, in its unit."""
    end = start + dt.timedelta(days=6)
    week = [s for s in sessions if start <= s.date <= end]
    counts = {"planned": len(week), "done": 0, "partial": 0, "missed": 0, "replaced": 0, "open": 0}
    due = done = 0.0
    for s in week:
        status = links.get(s.key)
        if status is None:
            counts["open"] += 1
            continue
        due += s.amount
        if status in DONE + PARTIAL:
            counts["done" if status in DONE else "partial"] += 1
            done += _done_amount(s, status, linked, acts, sport)
        else:
            counts["missed" if status == "missed" else "replaced"] += 1
    long = next((s for s in week if s.role == "long"), None)
    rpes = [feedback[s.key].rpe for s in week if s.role in SPORT_EASY[sport] and s.key in feedback]
    return SportWeekFacts(
        start,
        week,
        _round_u(sum(s.amount for s in week)),
        _round_u(due),
        _round_u(done),
        Pct(round(100.0 * done / due, 1)) if due > 0 else None,
        counts,
        long,
        links.get(long.key) if long is not None else None,
        _mean(rpes),
    )


def _steps_time(steps: Any, times: int = 1) -> List[Tuple[Mapping[str, Any], int]]:
    """A stored session's leaf steps with how often each is done (repeats unrolled)."""
    out: List[Tuple[Mapping[str, Any], int]] = []
    for st in steps if isinstance(steps, list) else []:
        if not isinstance(st, dict):
            continue
        if st.get("type") == "repeat":
            out.extend(_steps_time(st.get("steps"), times * int(st.get("times") or 1)))
        else:
            out.append((st, times))
    return out


def _planned_power_pct(s: Mapping[str, Any]) -> Optional[float]:
    """A ride's planned average % FTP over its timed steps (a step without a target at the easy band's middle);
    None without a power target."""
    import plan_bike

    easy = sum(float(x) for x in plan_bike.RULES["power_pct"]["easy"]) / 2
    total = weighted = 0.0
    seen = False
    for st, times in _steps_time(s.get("steps")):
        secs = float(st.get("time_s") or 0.0) * times
        pct = st.get("power_pct")
        if isinstance(pct, list) and len(pct) == 2:
            seen = True
            mid = (float(pct[0]) + float(pct[1])) / 2
        else:
            mid = easy
        total += secs
        weighted += secs * mid
    return weighted / total if seen and total > 0 else None


def _planned_swim_speed(s: Mapping[str, Any]) -> Optional[float]:
    """A swim's planned moving speed (m/s): its metres over its minutes without the rests."""
    rest = sum(
        float(st.get("time_s") or 0.0) * times for st, times in _steps_time(s.get("steps")) if st.get("type") == "rest"
    )
    minutes = s.get("minutes")
    meters = amount_of(s, "swim")
    if not isinstance(minutes, (int, float)) or isinstance(minutes, bool):
        return None
    moving = float(minutes) * 60.0 - rest
    return meters / moving if moving > 0 and meters > 0 else None


def _quality_ratio(s: SportSession, act: Run, sport: str, ftp: Optional[float]) -> Optional[Tuple[float, str]]:
    """(the activity's ratio to its planned average, the metric) for A5, or None."""
    if act.sport is not None and act.sport != sport:
        return None
    if sport == "bike":
        pct = _planned_power_pct(s.raw)
        if pct is None or not ftp or act.power_w is None or act.power_w <= 0:
            return None
        return round(act.power_w / (float(ftp) * pct / 100.0), 3), "quality_power_vs_plan"
    planned = _planned_swim_speed(s.raw)
    speed: Optional[float] = None
    if act.km is not None and act.moving_s:
        speed = float(act.km) * 1000.0 / float(act.moving_s)
    elif act.speed_mps is not None:
        speed = float(act.speed_mps)
    if planned is None or speed is None or speed <= 0:
        return None
    return round(speed / planned, 3), "quality_speed_vs_plan"


def _ftp_of(body: Mapping[str, Any]) -> Optional[float]:
    start = body.get("start") if isinstance(body.get("start"), dict) else {}
    ftp = (start or {}).get("ftp_w")
    return float(ftp) if isinstance(ftp, (int, float)) and not isinstance(ftp, bool) and ftp > 0 else None


def review_sport_week(
    plan_id: str,
    body: Mapping[str, Any],
    week_start: dt.date,
    today: dt.date,
    links: Mapping[str, Optional[str]],
    linked: Mapping[str, Optional[int]],
    acts: Mapping[int, Run],
    feedback: Mapping[str, Feedback],
    health: Health,
    sport: str,
    rules: Mapping[str, Any] = REVIEW_RULES,
) -> Dict[str, Any]:
    """review_week for the rides (sport bike, in minutes) or the swims (sport swim, in metres) of the stored plan."""
    unit, field = SPORT_UNITS[sport], SPORT_FIELD[sport]
    one, many = SPORT_NOUN[sport]
    eps = SPORT_EPS[sport]
    quality_roles = SPORT_QUALITY[sport]
    sessions = sport_sessions_of(body, sport)
    this = sport_week_facts(sessions, week_start, links, linked, acts, feedback, sport)
    prev = sport_week_facts(sessions, week_start - dt.timedelta(days=7), links, linked, acts, feedback, sport)
    nxt_start = week_start + dt.timedelta(days=7)
    nxt = [s for s in sessions if nxt_start <= s.date <= nxt_start + dt.timedelta(days=6)]
    nxt_amount = _round_u(sum(s.amount for s in nxt))
    nxt_long = next((s for s in nxt if s.role == "long"), None)
    nxt_quality = [s for s in nxt if s.role in quality_roles]
    pains = [(s, feedback[s.key]) for s in this.sessions if s.key in feedback]
    pain_max = max((f.pain for _s, f in pains), default=None)
    sharp = any(f.sharp for _s, f in pains)
    changes: List[Dict[str, Any]] = []
    future = bool(nxt) and nxt_start + dt.timedelta(days=6) >= today
    ns = nxt_start.isoformat()

    def change(
        rule: str,
        kind: str,
        frm: Any,
        to: Any,
        reason: str,
        metric: str,
        value: Any,
        threshold: Any,
        edits: List[Dict[str, Any]],
        advice: Optional[str] = None,
        also: Optional[List[Dict[str, Any]]] = None,
        day: Optional[dt.date] = None,
    ) -> None:
        c = _change(plan_id, week_start, rule, kind, frm, to, reason, metric, value, threshold, edits, advice, also)
        c["change_id"] = change_id(plan_id, week_start, rule, kind, sport, day)
        changes.append(c)

    def cap_next(
        rule: str,
        kind: str,
        to_amount: float,
        reason: str,
        metric: str,
        value: Any,
        threshold: Any,
        advice: Optional[str] = None,
        also: Optional[List[Dict[str, Any]]] = None,
    ) -> bool:
        to = _round_u(to_amount)
        if not (future and to < nxt_amount - eps):
            return False
        change(
            rule,
            kind,
            {"week_start": ns, field: nxt_amount},
            {"week_start": ns, field: to},
            reason.format(to=_fmt_u(to, sport), frm=_fmt_u(nxt_amount, sport)),
            metric,
            value,
            threshold,
            [{"op": "cap_week", "sport": sport, "week_start": ns, "amount": to}],
            advice,
            also,
        )
        return True

    # A1: completion of the due volume
    if this.completion_pct is not None and this.completion_pct < float(rules["completion_min_pct"]):
        cap_next(
            "A1",
            "repeat_volume",
            this.planned,
            f"You did {_fmt(this.completion_pct)}% of this week's due {many} (under "
            f"{rules['completion_min_pct']}%), so next week's {many} repeat this week's {{to}} instead of {{frm}}.",
            "completion_pct",
            this.completion_pct,
            rules["completion_min_pct"],
        )
    # A2: HRV down or short nights; ACWR only with another signal (the easy sessions of this sport)
    deload_to = this.planned * float(rules["deload_factor"])
    a2_text = f" Next week's {many} become a deload at {{to}} instead of {{frm}}."
    a2 = _a2_signal(health, this.easy_rpe, rules, many)
    if a2 is not None:
        lead, metric, value, threshold, also = a2
        cap_next("A2", "early_deload", deload_to, lead + a2_text, metric, value, threshold, also=also)
    # A3: a missed long session
    if (
        this.long is not None
        and this.long_status == "missed"
        and future
        and nxt_long is not None
        and this.long.amount < nxt_long.amount - eps
    ):
        change(
            "A3",
            f"long_{one}_{unit}",
            {"key": nxt_long.key, "date": nxt_long.date.isoformat(), field: nxt_long.amount},
            {"key": nxt_long.key, "date": nxt_long.date.isoformat(), field: this.long.amount},
            f"This week's {_fmt_u(this.long.amount, sport)} long {one} was missed, so next week's long {one} stays "
            f"at {_fmt_u(this.long.amount, sport)} instead of {_fmt_u(nxt_long.amount, sport)}.",
            f"missed_long_{unit}",
            this.long.amount,
            nxt_long.amount,
            [{"op": "cap_long", "sport": sport, "week_start": ns, "amount": this.long.amount}],
        )
    # A4: easy sessions felt hard two weeks in a row (no band to slow: the next week only gets shorter)
    if (
        this.easy_rpe is not None
        and prev.easy_rpe is not None
        and this.easy_rpe >= float(rules["easy_rpe"])
        and prev.easy_rpe >= float(rules["easy_rpe"])
    ):
        cut = float(rules["easy_rpe_week_cut"])
        if future and nxt_amount > 0:
            to = _round_u(nxt_amount * (1 - cut))
            change(
                "A4",
                "cut_week",
                {"week_start": ns, field: nxt_amount},
                {"week_start": ns, field: to},
                f"Your easy {many} averaged RPE {_fmt(this.easy_rpe)} this week and {_fmt(prev.easy_rpe)} last "
                f"week (threshold {rules['easy_rpe']}), so next week's {many} are {round(cut * 100)}% shorter: "
                f"{_fmt_u(to, sport)} instead of {_fmt_u(nxt_amount, sport)}.",
                "easy_rpe_mean",
                this.easy_rpe,
                rules["easy_rpe"],
                [{"op": "cut_week", "sport": sport, "week_start": ns, "share": cut}],
            )
    # A5: quality above target at a low RPE
    ftp = _ftp_of(body)
    best: Optional[Tuple[float, SportSession, int, str]] = None
    for s in this.sessions:
        if s.role not in quality_roles or s.key not in feedback or s.amount <= 0:
            continue
        if links.get(s.key) not in DONE + PARTIAL or feedback[s.key].rpe > int(rules["quality_rpe_max"]):
            continue
        aid = linked.get(s.key)
        act = acts.get(aid) if aid is not None else None
        got = _quality_ratio(s, act, sport, ftp) if act is not None else None
        if got is not None and got[0] >= float(rules["quality_speed_over"]) and (best is None or got[0] > best[0]):
            best = (got[0], s, feedback[s.key].rpe, got[1])
    if best is not None:
        ratio, s, rpe, metric = best
        what = "power" if sport == "bike" else "speed"
        test = "an FTP test" if sport == "bike" else "a threshold swim test"
        change(
            "A5",
            "threshold_retest",
            {"key": s.key},
            {"suggest": "threshold_retest"},
            f"Your {s.role} {one} on {s.date.isoformat()} averaged {round((ratio - 1) * 100, 1)}% more {what} than "
            f"planned at RPE {rpe} (thresholds {round((float(rules['quality_speed_over']) - 1) * 100)}% and RPE "
            f"{rules['quality_rpe_max']}), so {test} is suggested.",
            metric,
            ratio,
            rules["quality_speed_over"],
            [],
            ADVICE_RETEST_SPORT[sport],
        )
    # A6: pain after this sport's sessions
    if (pain_max is not None and pain_max >= int(rules["pain"])) or sharp:
        what = f"pain {pain_max}" + (" (sharp)" if sharp else "")
        metric, value, threshold = _pain_evidence(pain_max, sharp, rules)
        held = cap_next(
            "A6",
            "hold_progression",
            min(this.planned, nxt_amount),
            f"You reported {what} after this week's {many} (threshold {rules['pain']} or sharp), so next "
            f"week's {many} hold this week's {{to}} instead of {{frm}}.",
            metric,
            value,
            threshold,
            ADVICE_PAIN,
        )
        if not held and not (future and nxt_quality):
            change(
                "A6",
                "pain_advice",
                {"pain": pain_max, "sharp": sharp},
                {"advice": "see a physiotherapist or doctor"},
                f"You reported {what} after this week's {many} (threshold {rules['pain']} or sharp). Next week "
                f"already holds this week's {many}, so the plan stays as it is; if the pain persists or is sharp, "
                "see a physiotherapist or doctor.",
                metric,
                value,
                threshold,
                [],
                ADVICE_PAIN,
            )
        if future and nxt_quality:
            change(
                "A6",
                "drop_quality",
                {"week_start": ns, "quality": [s.role for s in nxt_quality]},
                {"week_start": ns, "quality": []},
                f"You reported {what} after this week's {many} (threshold {rules['pain']} or sharp), so next "
                + (
                    f"week's quality {one} becomes an easy {one}."
                    if len(nxt_quality) == 1
                    else f"week's {len(nxt_quality)} quality {many} become easy {many}."
                ),
                metric,
                value,
                threshold,
                [{"op": "easy_quality", "sport": sport, "week_start": ns}],
                ADVICE_PAIN,
            )
    # A7: after a missed week, at most 1.10 x the last week that was done
    if this.due > 0 and this.done <= 0:
        back = week_start - dt.timedelta(days=7)
        first = min((s.date for s in sessions), default=week_start)
        while back >= pe.monday(first):
            facts = sport_week_facts(sessions, back, links, linked, acts, feedback, sport)
            if facts.done > 0:
                cap_next(
                    "A7",
                    "cap_after_missed_week",
                    facts.done * float(rules["missed_week_cap"]),
                    f"This week's {many} were missed, so next week's are at most {rules['missed_week_cap']} x "
                    f"the {_fmt_u(facts.done, sport)} of the week of {back.isoformat()}: {{to}} instead of "
                    "{frm}.",
                    f"last_done_week_{unit}",
                    facts.done,
                    rules["missed_week_cap"],
                )
                break
            back -= dt.timedelta(days=7)
    # A8: a red day, or a daily cap of rest or no_hard (v2), with a quality session of this sport today
    a8 = _sport_a8(sessions, today, links, sport, health, rules)
    if a8 is not None:
        change(*a8)
    metrics = {
        "week_start": week_start.isoformat(),
        "unit": unit,
        "planned": this.planned,
        "due": this.due,
        "done": this.done,
        "completion_pct": this.completion_pct,
        "sessions": this.counts,
        "long": (
            {"key": this.long.key, field: this.long.amount, "status": this.long_status}
            if this.long is not None
            else None
        ),
        "easy_rpe_mean": this.easy_rpe,
        "easy_rpe_mean_prev_week": prev.easy_rpe,
        **_health_metrics(pain_max, sharp, health),
        "next_week": {"week_start": ns, "planned": nxt_amount if nxt else None},
    }
    return {"rules_version": REVIEW_RULES_VERSION, "metrics": metrics, "changes": changes}


def _sport_a8(
    sessions: Sequence[Any],
    today: dt.date,
    links: Mapping[str, Optional[str]],
    sport: str,
    health: Health,
    rules: Any,
) -> Optional[Tuple[Any, ...]]:
    """review_sport_week's A8 change of a quality ride or swim today still to do (not linked done or partly done),
    as the arguments of its change() (no advice, then also, then the day), or None. A long ride or swim stays: the
    v2 long-session swap is the long run's only."""
    a8 = _a8_trigger(health, rules)
    todays = next(
        (
            s
            for s in sessions
            if s.date == today and a8_swappable(sport, s.role) and links.get(s.key) not in DONE + PARTIAL
        ),
        None,
    )
    if todays is None or a8 is None:
        return None
    why, metric, value, threshold, also = a8
    one = SPORT_NOUN[sport][0]
    return (
        "A8",
        "easy_today",
        {"key": todays.key, "date": today.isoformat(), "role": todays.role},
        {"key": todays.key, "date": today.isoformat(), "role": "easy"},
        f"{why}, so today's {todays.role} {one} becomes an easy {one} of at most the same length (or rest).",
        metric,
        value,
        threshold,
        [{"op": "easy_day", "sport": sport, "date": today.isoformat()}],
        None,
        also,
        today,
    )


def a8_swappable(sport: Optional[str], role: Optional[str]) -> bool:
    """True for a session A8 can ease (on its day, while not done): a run's quality session or long run (v2), or a
    ride's or a swim's quality session; never a race, a long ride or swim, an easy session or another sport.
    daily_status' plan_swap pointer asks this too, so the pointer and the review agree."""
    if sport in (None, "run"):
        return role in pe.QUALITY_ROLES or role == "long"
    return role in SPORT_QUALITY.get(str(sport), ())


def a8_today(body: Mapping[str, Any], today: dt.date) -> bool:
    """True when A8 may change a session today: a quality session of any sport, or (v2) a long run. The review then
    reads today's daily status (its level and caps)."""
    if any(s.date == today and a8_swappable("run", s.role) for s in sessions_of(body)):
        return True
    return any(
        s.date == today and a8_swappable(sport, s.role) for sport in SPORT_UNITS for s in sport_sessions_of(body, sport)
    )


def quality_today(body: Mapping[str, Any], today: dt.date) -> bool:
    """True when the plan has a quality session of any sport today (A8 then reads today's daily level)."""
    if any(s.date == today and s.role in pe.QUALITY_ROLES for s in sessions_of(body)):
        return True
    return any(
        s.date == today and s.role in SPORT_QUALITY[sport]
        for sport in SPORT_UNITS
        for s in sport_sessions_of(body, sport)
    )


def review_plan(
    plan_id: str,
    body: Mapping[str, Any],
    week_start: dt.date,
    today: dt.date,
    links: Mapping[str, Optional[str]],
    linked: Mapping[str, Optional[int]],
    acts: Mapping[int, Run],
    feedback: Mapping[str, Feedback],
    health: Health,
    rules: Mapping[str, Any] = REVIEW_RULES,
) -> Dict[str, Any]:
    """The review of every sport the plan schedules. A run-only plan (or one without sessions): review_week's
    answer as it was. Otherwise {rules_version, sports, metrics: {week_start, by_sport}, changes}: each sport
    reviewed in its own unit and each change labelled with its "sport"."""
    sports = plan_sports_of(body)
    if sports in ([], ["run"]):
        return review_week(plan_id, body, week_start, today, links, linked, acts, feedback, health, rules)
    by_sport: Dict[str, Any] = {}
    changes: List[Dict[str, Any]] = []
    for sport in sports:
        if sport == "run":
            one = review_week(plan_id, body, week_start, today, links, linked, acts, feedback, health, rules)
        else:
            one = review_sport_week(
                plan_id, body, week_start, today, links, linked, acts, feedback, health, sport, rules
            )
        by_sport[sport] = one["metrics"]
        changes.extend({**c, "sport": sport} for c in one["changes"])
    return {
        "rules_version": REVIEW_RULES_VERSION,
        "sports": sports,
        "metrics": {"week_start": week_start.isoformat(), "by_sport": by_sport},
        "changes": changes,
    }
