"""The week's numbers and the rules A1-A8 on a run plan: review_week."""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import plan_engine as pe

from plan_review.rules import (
    ADVICE_PAIN,
    ADVICE_RETEST,
    CAP_WORDS,
    DONE,
    EASY_ROLES,
    EPS_KM,
    Km,
    MAX_EASY_BAND_SLOWDOWN,
    PARTIAL,
    Pct,
    REVIEW_RULES,
    REVIEW_RULES_VERSION,
)
from plan_review.sessions import (
    Feedback,
    Health,
    Run,
    Session,
    _StoredPaces,
    _bands,
    _floor_m,
    _in_week,
    _km,
    _mean,
    _run_km,
    a8_cap,
    change_id,
    runs_only,
    sessions_of,
)


# --- the week's numbers -----------------------------------------------------------------------------------------


@dataclasses.dataclass
class WeekFacts:
    start: dt.date
    sessions: List[Session]
    planned_km: Km
    due_km: Km
    done_km: Km
    completion_pct: Optional[Pct]
    counts: Dict[str, int]
    long: Optional[Session]
    long_status: Optional[str]
    easy_rpe: Optional[float]


def week_facts(
    sessions: Sequence[Session],
    start: dt.date,
    links: Mapping[str, Optional[str]],
    linked: Mapping[str, Optional[int]],
    runs: Mapping[int, Run],
    feedback: Mapping[str, Feedback],
) -> WeekFacts:
    """One week's planned, due and done km. A session is due once it has a link status; a done or partial
    run counts its distance up to the session's planned km (a done run without a distance counts the planned
    km, a partial one nothing)."""
    week = _in_week(sessions, start)
    counts = {"planned": len(week), "done": 0, "partial": 0, "missed": 0, "replaced": 0, "open": 0}
    due = done = 0.0
    for s in week:
        status = links.get(s.key)
        if status is None:
            counts["open"] += 1
            continue
        due += s.km
        if status in DONE + PARTIAL:
            counts["done" if status in DONE else "partial"] += 1
            aid = linked.get(s.key)
            run = runs.get(aid) if aid is not None else None
            km = _run_km(run)
            got = km if km is not None else (s.km if status in DONE else 0.0)
            done += min(float(got), float(s.km))
        else:
            counts["missed" if status == "missed" else "replaced"] += 1
    long = next((s for s in week if s.role == "long"), None)
    rpes = [feedback[s.key].rpe for s in week if s.role in EASY_ROLES and s.key in feedback]
    return WeekFacts(
        start,
        week,
        _km(s.km for s in week),
        Km(round(due, 1)),
        Km(round(done, 1)),
        Pct(round(100.0 * done / due, 1)) if due > 0 else None,
        counts,
        long,
        links.get(long.key) if long is not None else None,
        _mean(rpes),
    )


# --- the rules ---------------------------------------------------------------------------------------------------


def _change(
    plan_id: str,
    week: dt.date,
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
) -> Dict[str, Any]:
    evidence: Dict[str, Any] = {"metric": metric, "value": value, "threshold": threshold}
    if also:
        evidence["also"] = also
    out: Dict[str, Any] = {
        "change_id": change_id(plan_id, week, rule, kind, day=day),
        "rule": rule,
        "kind": kind,
        "from": frm,
        "to": to,
        "reason": reason,
        "evidence": evidence,
        "edits": edits,
    }
    if advice:
        out["advice"] = advice
    return out


def _fmt(x: float) -> str:
    return f"{x:.1f}"


CAP_THRESHOLD = "no_hard"  # A8 (v2): the evidence threshold of a daily cap (no_hard or stricter)


def _cap_why(cap: str) -> str:
    return f"Today's daily status caps the advice (cap {cap}: {CAP_WORDS.get(cap, cap)})"


def _a8_trigger(
    health: Health, rules: Mapping[str, Any]
) -> Optional[Tuple[str, str, Any, Any, Optional[List[Dict[str, Any]]]]]:
    """A8's trigger for a quality session today: (the reason's first half, metric, value, threshold, also), or
    None. A red level comes first (its v1 evidence and reason, the cap in evidence.also); else a daily cap of rest
    or no_hard (v2). None on a day a red flag was logged (Health.red_flag)."""
    if health.red_flag:
        return None
    cap = a8_cap(health, rules)
    if health.today_level == rules["red_level"]:
        also = [{"metric": "daily_cap", "value": cap, "threshold": CAP_THRESHOLD}] if cap else None
        why = f"Today's daily status is red (rule level {rules['red_level']})"
        return why, "daily_level", health.today_level, rules["red_level"], also
    if cap is not None:
        return _cap_why(cap), "daily_cap", cap, CAP_THRESHOLD, None
    return None


def _easy_long_m(body: Mapping[str, Any], km: float) -> float:
    """A8's easy run in place of a long run of `km` (v2), in metres: at most the plan's easy-run cap (easy_max_min
    at the middle of the stored easy band, plan_engine's own cap, 100 m down), never more than the long run and
    never under the easy minimum (unless the long run is shorter). Without an easy band, the long run's length."""
    meters = float(km) * 1000.0
    mid = _StoredPaces(_bands(body)).mid("easy")
    if mid is not None:
        meters = min(meters, _floor_m(float(mid) * float(pe.RULES["easy_max_min"]) * 60.0))
    return max(meters, min(float(km) * 1000.0, float(pe.RULES["easy_min_km"]) * 1000.0))


def _a8_changes(
    plan_id: str,
    body: Mapping[str, Any],
    week_start: dt.date,
    today: dt.date,
    sessions: Sequence[Session],
    links: Mapping[str, Optional[str]],
    health: Health,
    rules: Mapping[str, Any],
) -> List[Dict[str, Any]]:
    """A8's changes of the runs today: a quality session on a red day or a rest or no_hard cap, or (v2) the long
    run on such a cap. A session already done or partly done (its link) is left as it is."""
    out: List[Dict[str, Any]] = []
    # A8: a red day, or a daily cap of rest or no_hard (v2), with a quality session today; with such a cap a long
    # run today too (v2). Only a session still to do: easing a finished run would only lower the later long runs.
    a8 = _a8_trigger(health, rules)
    open_today = [s for s in sessions if s.date == today and links.get(s.key) not in DONE + PARTIAL]
    todays = next((s for s in open_today if s.role in pe.QUALITY_ROLES), None)
    if todays is not None and a8 is not None:
        why, metric, value, threshold, also = a8
        out.append(
            _change(
                plan_id,
                week_start,
                "A8",
                "easy_today",
                {"key": todays.key, "date": today.isoformat(), "role": todays.role},
                {"key": todays.key, "date": today.isoformat(), "role": "easy"},
                f"{why}, so today's {todays.role} session becomes an easy run of the same distance (or rest).",
                metric,
                value,
                threshold,
                [{"op": "easy_day", "date": today.isoformat()}],
                also=also,
                day=today,
            )
        )
    # The long run's swap keeps A8's kind (easy_today: plan_store.CHANGE_KINDS, plan_writes' today rule) and its
    # change id (the day's); a day has one run, so never beside a quality session's.
    long_today = next((s for s in open_today if s.role == "long"), None)
    cap = a8_cap(health, rules)
    if todays is None and long_today is not None and cap is not None:
        max_km = round(_easy_long_m(body, float(long_today.km)) / 1000.0, 1)
        out.append(
            _change(
                plan_id,
                week_start,
                "A8",
                "easy_today",
                {"key": long_today.key, "date": today.isoformat(), "role": "long"},
                {"key": long_today.key, "date": today.isoformat(), "role": "easy", "max_km": max_km},
                f"{_cap_why(cap)}, so today's long run becomes an easy run of at most {_fmt(max_km)} km (or rest); "
                "a later long run the plan's long-run step then holds lower is shortened too.",
                "daily_cap",
                cap,
                CAP_THRESHOLD,
                [{"op": "easy_long_day", "date": today.isoformat()}],
                day=today,
            )
        )
    return out


def _a2_signal(
    health: Health, easy_rpe: Optional[float], rules: Mapping[str, Any], easy_noun: str
) -> Optional[Tuple[str, str, Any, Any, Optional[List[Dict[str, Any]]]]]:
    """Rule A2's signal, shared by the run and the sport review (1.4.1 review R4): (the reason's first sentence,
    metric, value, threshold, also) for HRV down, else short nights, else a high ACWR with easy sessions (of
    `easy_noun`, e.g. "runs") at or above acwr_easy_rpe; None when none holds. ACWR alone never deloads."""
    acwr_high = health.acwr is not None and health.acwr > float(rules["acwr_max"])
    acwr_ev = {"metric": "acwr", "value": health.acwr, "threshold": rules["acwr_max"]} if acwr_high else None
    if "hrv_down" in health.flags:
        drop = (
            round(health.hrv_28d - health.hrv_7d, 1)
            if health.hrv_7d is not None and health.hrv_28d is not None
            else None
        )
        lead = (
            f"Your 7-day HRV average is {_fmt(drop)} ms below the 28-day average (threshold {rules['hrv_drop_ms']} ms)."
            if drop is not None
            else "Your 7-day HRV average is below Garmin's balanced range."
        )
        return lead, "hrv_drop_ms", drop, rules["hrv_drop_ms"], [acwr_ev] if acwr_ev else None
    if "short_nights" in health.flags:
        return (
            f"You had {health.short_nights} nights under 6 h this week (threshold {rules['short_nights']}).",
            "short_nights",
            health.short_nights,
            rules["short_nights"],
            [acwr_ev] if acwr_ev else None,
        )
    if acwr_high and easy_rpe is not None and easy_rpe >= float(rules["acwr_easy_rpe"]):
        return (
            f"Garmin's ACWR is {health.acwr} (above {rules['acwr_max']}) and your easy {easy_noun} felt RPE "
            f"{_fmt(easy_rpe)} (threshold {rules['acwr_easy_rpe']}).",
            "acwr",
            health.acwr,
            rules["acwr_max"],
            [{"metric": "easy_rpe_mean", "value": easy_rpe, "threshold": rules["acwr_easy_rpe"]}],
        )
    return None


def _pain_evidence(pain_max: Optional[int], sharp: bool, rules: Mapping[str, Any]) -> Tuple[str, Any, Any]:
    """Rule A6's evidence (metric, value, threshold): sharp pain under the pain threshold names sharp, else pain."""
    if sharp and (pain_max or 0) < int(rules["pain"]):
        return "sharp", True, True
    return "pain", pain_max, rules["pain"]


def _health_metrics(pain_max: Optional[int], sharp: bool, health: Health) -> Dict[str, Any]:
    """The pain and health half of a review's metrics, in the answer's key order."""
    return {
        "pain_max": pain_max,
        "sharp": sharp,
        "hrv": {"avg_7d": health.hrv_7d, "avg_28d": health.hrv_28d},
        "short_nights": health.short_nights,
        "acwr": health.acwr,
        "flags": list(health.flags),
        "today_level": health.today_level,
        "today_caps": list(health.today_caps),
    }


def review_week(
    plan_id: str,
    body: Mapping[str, Any],
    week_start: dt.date,
    today: dt.date,
    links: Mapping[str, Optional[str]],
    linked: Mapping[str, Optional[int]],
    runs: Mapping[int, Run],
    feedback: Mapping[str, Feedback],
    health: Health,
    rules: Mapping[str, Any] = REVIEW_RULES,
) -> Dict[str, Any]:
    """{metrics, changes}: the review of the week from week_start (a Monday) of the stored plan `body`.
    links: session key -> link status (None: not settled); linked: key -> linked activity id; runs: activity
    id -> Run; feedback: key -> Feedback."""
    sessions = sessions_of(body)
    this = week_facts(sessions, week_start, links, linked, runs, feedback)
    prev = week_facts(sessions, week_start - dt.timedelta(days=7), links, linked, runs, feedback)
    nxt_start = week_start + dt.timedelta(days=7)
    nxt = _in_week(sessions, nxt_start)
    nxt_km = _km(s.km for s in nxt)
    nxt_long = next((s for s in nxt if s.role == "long"), None)
    nxt_quality = [s for s in nxt if s.role in pe.QUALITY_ROLES]
    pains = [(s, feedback[s.key]) for s in this.sessions if s.key in feedback]
    pain_max = max((f.pain for _s, f in pains), default=None)
    sharp = any(f.sharp for _s, f in pains)
    changes: List[Dict[str, Any]] = []
    # Only the next week can change, and only once it has not ended (its sessions may still be rebuilt).
    future = bool(nxt) and nxt_start + dt.timedelta(days=6) >= today

    def cap_next(
        rule: str,
        kind: str,
        to_km: float,
        reason: str,
        metric: str,
        value: Any,
        threshold: Any,
        advice: Optional[str] = None,
        also: Optional[List[Dict[str, Any]]] = None,
    ) -> bool:
        to = Km(round(to_km, 1))
        if not (future and to < nxt_km - EPS_KM):
            return False
        changes.append(
            _change(
                plan_id,
                week_start,
                rule,
                kind,
                {"week_start": nxt_start.isoformat(), "km": nxt_km},
                {"week_start": nxt_start.isoformat(), "km": to},
                reason.format(to=_fmt(to), frm=_fmt(nxt_km)),
                metric,
                value,
                threshold,
                [{"op": "cap_week", "week_start": nxt_start.isoformat(), "km": to}],
                advice,
                also,
            )
        )
        return True

    # A1: completion of the due km
    if this.completion_pct is not None and this.completion_pct < float(rules["completion_min_pct"]):
        cap_next(
            "A1",
            "repeat_volume",
            this.planned_km,
            f"You ran {_fmt(this.completion_pct)}% of this week's due km (under {rules['completion_min_pct']}%), "
            "so next week repeats this week's {to} km instead of {frm} km.",
            "completion_pct",
            this.completion_pct,
            rules["completion_min_pct"],
        )
    # A2: HRV down or short nights; ACWR only with another signal
    deload_to = this.planned_km * float(rules["deload_factor"])
    a2_text = " Next week becomes a deload at {to} km instead of {frm} km."
    a2 = _a2_signal(health, this.easy_rpe, rules, "runs")
    if a2 is not None:
        lead, metric, value, threshold, also = a2
        cap_next("A2", "early_deload", deload_to, lead + a2_text, metric, value, threshold, also=also)
    # A3: a missed long run
    if (
        this.long is not None
        and this.long_status == "missed"
        and future
        and nxt_long is not None
        and this.long.km < nxt_long.km - EPS_KM
    ):
        changes.append(
            _change(
                plan_id,
                week_start,
                "A3",
                "long_run_km",
                {"key": nxt_long.key, "date": nxt_long.date.isoformat(), "km": nxt_long.km},
                {"key": nxt_long.key, "date": nxt_long.date.isoformat(), "km": this.long.km},
                f"This week's {_fmt(this.long.km)} km long run was missed, so next week's long run stays at "
                f"{_fmt(this.long.km)} km instead of {_fmt(nxt_long.km)} km.",
                "missed_long_km",
                this.long.km,
                nxt_long.km,
                [{"op": "cap_long", "week_start": nxt_start.isoformat(), "km": this.long.km}],
            )
        )
    # A4: easy runs felt hard two weeks in a row
    if (
        this.easy_rpe is not None
        and prev.easy_rpe is not None
        and this.easy_rpe >= float(rules["easy_rpe"])
        and prev.easy_rpe >= float(rules["easy_rpe"])
    ):
        slow = float(rules["easy_band_slowdown"])
        current = (
            float(body.get("inputs", {}).get("easy_band_slowdown") or 0.0)
            if isinstance(body.get("inputs"), dict)
            else 0.0
        )
        target = round(min(MAX_EASY_BAND_SLOWDOWN, current + slow), 3)
        ev = ("easy_rpe_mean", this.easy_rpe, rules["easy_rpe"])
        lead = (
            f"Your easy runs averaged RPE {_fmt(this.easy_rpe)} this week and {_fmt(prev.easy_rpe)} last week "
            f"(threshold {rules['easy_rpe']})"
        )
        if target > current + 1e-9 and runs_only(body):
            changes.append(
                _change(
                    plan_id,
                    week_start,
                    "A4",
                    "easy_band",
                    {"slowdown": current},
                    {"slowdown": target},
                    lead + f", so the easy and long paces become {round(slow * 100)}% slower.",
                    *ev,
                    [{"op": "easy_band", "slowdown": target}],
                )
            )
        cut = float(rules["easy_rpe_week_cut"])
        if future and nxt_km > 0:
            to = Km(round(nxt_km * (1 - cut), 1))
            changes.append(
                _change(
                    plan_id,
                    week_start,
                    "A4",
                    "cut_week",
                    {"week_start": nxt_start.isoformat(), "km": nxt_km},
                    {"week_start": nxt_start.isoformat(), "km": to},
                    lead + f", so next week is {round(cut * 100)}% shorter: {_fmt(to)} km instead "
                    f"of {_fmt(nxt_km)} km.",
                    *ev,
                    [{"op": "cut_week", "week_start": nxt_start.isoformat(), "share": cut}],
                )
            )
    # A5: quality above target at a low RPE
    best: Optional[Tuple[float, Session, int]] = None
    for s in this.sessions:
        if s.role not in pe.QUALITY_ROLES or s.key not in feedback or not s.minutes or s.km <= 0:
            continue
        if links.get(s.key) not in DONE + PARTIAL or feedback[s.key].rpe > int(rules["quality_rpe_max"]):
            continue
        aid = linked.get(s.key)
        run = runs.get(aid) if aid is not None else None
        if run is None or run.speed_mps is None:
            continue
        ratio = round(run.speed_mps / (s.km * 1000.0 / (s.minutes * 60.0)), 3)
        if ratio >= float(rules["quality_speed_over"]) and (best is None or ratio > best[0]):
            best = (ratio, s, feedback[s.key].rpe)
    if best is not None:
        ratio, s, rpe = best
        changes.append(
            _change(
                plan_id,
                week_start,
                "A5",
                "threshold_retest",
                {"key": s.key},
                {"suggest": "threshold_retest"},
                f"Your {s.role} session on {s.date.isoformat()} averaged {round((ratio - 1) * 100, 1)}% "
                f"faster than planned at RPE {rpe} (thresholds {round((float(rules['quality_speed_over']) - 1) * 100)}% "
                f"and RPE {rules['quality_rpe_max']}), so a threshold retest is suggested.",
                "quality_speed_vs_plan",
                ratio,
                rules["quality_speed_over"],
                [],
                ADVICE_RETEST,
            )
        )
    # A6: pain
    if (pain_max is not None and pain_max >= int(rules["pain"])) or sharp:
        what = f"pain {pain_max}" + (" (sharp)" if sharp else "")
        metric, value, threshold = _pain_evidence(pain_max, sharp, rules)
        held = cap_next(
            "A6",
            "hold_progression",
            min(this.planned_km, nxt_km),
            f"You reported {what} this week (threshold {rules['pain']} or sharp), so next week holds "
            "this week's {to} km instead of {frm} km.",
            metric,
            value,
            threshold,
            ADVICE_PAIN,
        )
        if not held and not (future and nxt_quality):
            # Nothing left to hold or drop (or no next week): the advice is still a change of its own.
            changes.append(
                _change(
                    plan_id,
                    week_start,
                    "A6",
                    "pain_advice",
                    {"pain": pain_max, "sharp": sharp},
                    {"advice": "see a physiotherapist or doctor"},
                    f"You reported {what} this week (threshold {rules['pain']} or sharp). Next week already holds "
                    "this week's load, so the plan stays as it is; if the pain persists or is sharp, see a "
                    "physiotherapist or doctor.",
                    metric,
                    value,
                    threshold,
                    [],
                    ADVICE_PAIN,
                )
            )
        if future and nxt_quality:
            changes.append(
                _change(
                    plan_id,
                    week_start,
                    "A6",
                    "drop_quality",
                    {"week_start": nxt_start.isoformat(), "quality": [s.role for s in nxt_quality]},
                    {"week_start": nxt_start.isoformat(), "quality": []},
                    f"You reported {what} this week (threshold {rules['pain']} or sharp), so next week's "
                    f"{len(nxt_quality)} quality session{'s' if len(nxt_quality) != 1 else ''} become easy runs.",
                    metric,
                    value,
                    threshold,
                    [{"op": "easy_quality", "week_start": nxt_start.isoformat()}],
                    ADVICE_PAIN,
                )
            )
    # A7: after a missed week, at most 1.10 x the last week that was done
    if this.due_km > 0 and this.done_km <= 0:
        back = week_start - dt.timedelta(days=7)
        first = min((s.date for s in sessions), default=week_start)
        while back >= pe.monday(first):
            facts = week_facts(sessions, back, links, linked, runs, feedback)
            if facts.done_km > 0:
                cap_next(
                    "A7",
                    "cap_after_missed_week",
                    facts.done_km * float(rules["missed_week_cap"]),
                    f"This week was missed, so next week is at most {rules['missed_week_cap']} x the "
                    f"{_fmt(facts.done_km)} km of the week of {back.isoformat()}: {{to}} km instead of {{frm}} km.",
                    "last_done_week_km",
                    facts.done_km,
                    rules["missed_week_cap"],
                )
                break
            back -= dt.timedelta(days=7)
    changes.extend(_a8_changes(plan_id, body, week_start, today, sessions, links, health, rules))
    metrics = {
        "week_start": week_start.isoformat(),
        "planned_km": this.planned_km,
        "due_km": this.due_km,
        "done_km": this.done_km,
        "completion_pct": this.completion_pct,
        "sessions": this.counts,
        "long_run": (
            {"key": this.long.key, "km": this.long.km, "status": this.long_status} if this.long is not None else None
        ),
        "easy_rpe_mean": this.easy_rpe,
        "easy_rpe_mean_prev_week": prev.easy_rpe,
        **_health_metrics(pain_max, sharp, health),
        "next_week": {"week_start": nxt_start.isoformat(), "planned_km": nxt_km if nxt else None},
    }
    return {"rules_version": REVIEW_RULES_VERSION, "metrics": metrics, "changes": changes}
