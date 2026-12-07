"""The weekly plan review (Stage 4, review rules v2): proposals that only hold or reduce load.

Pure and standard library only, like plan_engine: review_week() takes one reviewed week of a stored plan (its
sessions, the tracked links, the athlete's RPE and pain, the linked runs' distance and speed) and the week's
health numbers (weekly_status' flags, the short nights, HRV, Garmin's ACWR, today's daily level and caps) and returns
the metrics and the proposed changes. Each change has a change_id, its rule (A1-A8), a kind, from and to, a
one-sentence reason that cites its number, evidence {metric, value, threshold}, and the edits it stands for in
machine form. docs/training-plan.md "Plan review rules v2" says the rules in words; REVIEW_RULES holds every
number and is echoed in plan_review_week's answer.

A change never raises load: every proposal targets the week after the reviewed one (or today, A8) and is
proposed only when its value is below the plan's (A6's advice is a change of its own when nothing is left to
hold or drop). apply_changes() patches the stored version the athlete reviewed: every stored session stays as
it is, and only the sessions after today a change targets are shortened, dropped or eased (today's only for
A8), at the bands the stored plan already uses; a shortened long session is the next normal week's step
reference, so the later long sessions the step then holds lower are shortened too, and the version records every
week each change altered (review "weeks"). The patch is checked again: rule_problems() (the plan rules a
shortening can break, by the planners' own checks on the stored sessions, week by week) and no_raise() against
the stored plan refuse a change, with the rule that blocks it.
The patched version's plan_basis counts each cut week at its cut size and keeps a cap with its week
(_review_basis), so a later rebuild of the plan keeps the cut and grows the weeks after it from it.

The rules (REVIEW_RULES; one week Monday to Sunday, "next week" the week after it):
  A1 completion of the week's due km (runs linked done or partial, each counted up to its planned km, over the
     planned km of the sessions already settled) under 70% -> next week repeats this week's planned km;
  A2 HRV down or 3 or more short nights (weekly_status.evaluate_flags) -> next week becomes a deload
     (0.78 x this week's planned km); Garmin's ACWR above 1.3 counts only together with another signal (the
     week's mean easy RPE of 6 or more), never alone;
  A3 the week's long run missed -> next week's long run at most the missed length (the plan's cap and its
     2 km step still hold: the run only gets shorter);
  A4 mean easy-run RPE of 6 or more in this week and the week before -> the easy and long bands 3% slower
     (only in a plan of runs only, runs_only: easy_band_slowdown is a running plan's input), and next week's
     km 10% lower;
  A5 a quality session run at 2% or more above its planned average speed with RPE 5 or less -> suggest a
     threshold retest (advice: changes no session);
  A6 pain of 4 or more, or sharp pain, in the week -> next week holds this week's km and its quality sessions
     become easy runs, with the fixed text "see a physiotherapist or doctor" (only that advice when there is
     nothing to hold or drop);
  A7 a missed week (no due km done) -> next week at most 1.10 x the km of the last week that was done;
  A8 today's daily level red, or a daily cap of rest or no_hard (daily_status' caps; v2), while the plan has a
     quality session today -> that session becomes an easy run of the same distance; with such a cap a long run
     today too becomes an easy run, of at most the plan's easy-run length (v2, owner's decision Q4). A shorten cap
     never triggers A8, and a session already done or partly done today stays. v2 changed every change_id (the id
     hashes the rules version); an A8 id hashes its day too.

v4 step E (the block at the end): the same rules for rides (minutes) and swims (metres), review_plan() for every
sport a plan schedules (a run-only plan: review_week's answer unchanged), and the ride and swim edits.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
from typing import Any, Dict, Iterable, List, Mapping, NewType, Optional, Sequence, Set, Tuple

import plan_engine as pe
import plan_fitness
import plan_sport_overrides as pso
import plan_sports

Km = NewType("Km", float)
Pct = NewType("Pct", float)

REVIEW_RULES_VERSION = 2

REVIEW_RULES: Dict[str, Any] = {
    "completion_min_pct": 70,  # A1: under this share of the due km -> repeat this week's km
    "hrv_drop_ms": 5,  # A2: weekly_status' hrv_down flag (7-day average this far below the 28-day)
    "short_nights": 3,  # A2: weekly_status' short_nights flag (nights under 6 h)
    "acwr_max": 1.3,  # A2: Garmin's ACWR above this counts only with another signal
    "acwr_easy_rpe": 6,  # A2: ... the week's mean easy RPE at or above this
    "deload_factor": float(pe.RULES["deload_factor"]),  # A2: the early deload, of this week's planned km
    "easy_rpe": 6,  # A4: mean easy RPE at or above this in both weeks
    "easy_band_slowdown": 0.03,  # A4: the easy and long bands this share slower
    "easy_rpe_week_cut": 0.10,  # A4: next week's km this share lower
    "quality_rpe_max": 5,  # A5: RPE at or below this ...
    "quality_speed_over": 1.02,  # A5: ... and the run's average speed at least this x the planned average
    "pain": 4,  # A6: pain at or above this, or sharp pain
    "missed_week_cap": 1.10,  # A7: next week at most this x the last week that was done
    "red_level": "red",  # A8: daily_status' level
    "daily_caps": ["rest", "no_hard"],  # A8 (v2): daily_status' caps that ease today's session, strictest first
}
# A8 (v2): the words for a daily cap in a reason.
CAP_WORDS: Dict[str, str] = {"rest": "rest today", "no_hard": "easy only, no hard session"}
ADVICE_PAIN = (
    "Pain of 4 or more, or sharp pain: if it persists or is sharp, see a physiotherapist or doctor. "
    "Training guidance, not medical advice."
)
ADVICE_RETEST = (
    "A threshold retest (a 30-minute time trial or Garmin's guided lactate-threshold test) would "
    "update the pace bands; the plan keeps its bands until Garmin reports a new threshold."
)

DONE = ("done", "done_early", "done_late")
PARTIAL = ("partial", "partial_early", "partial_late")
EASY_ROLES = ("easy", "strides")
EPS_KM = 0.05
MAX_EASY_BAND_SLOWDOWN = pe.MAX_EASY_BAND_SLOWDOWN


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
    no_hard, shorten; empty when none or not read)."""

    flags: Tuple[str, ...] = ()
    hrv_7d: Optional[float] = None
    hrv_28d: Optional[float] = None
    short_nights: Optional[int] = None
    acwr: Optional[float] = None
    today_level: Optional[str] = None
    today_caps: Tuple[str, ...] = ()


def a8_cap(health: Health, rules: Mapping[str, Any] = REVIEW_RULES) -> Optional[str]:
    """The strictest of today's daily caps that A8 reads (rules["daily_caps"]: rest, then no_hard), or None. A
    shorten cap is not one: A8 keeps a session's length, which is not shortening."""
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
    or no_hard (v2)."""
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
    acwr_high = health.acwr is not None and health.acwr > float(rules["acwr_max"])
    acwr_ev = {"metric": "acwr", "value": health.acwr, "threshold": rules["acwr_max"]} if acwr_high else None
    deload_to = this.planned_km * float(rules["deload_factor"])
    a2_text = " Next week becomes a deload at {to} km instead of {frm} km."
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
        cap_next(
            "A2",
            "early_deload",
            deload_to,
            lead + a2_text,
            "hrv_drop_ms",
            drop,
            rules["hrv_drop_ms"],
            also=[acwr_ev] if acwr_ev else None,
        )
    elif "short_nights" in health.flags:
        cap_next(
            "A2",
            "early_deload",
            deload_to,
            f"You had {health.short_nights} nights under 6 h this week (threshold {rules['short_nights']})." + a2_text,
            "short_nights",
            health.short_nights,
            rules["short_nights"],
            also=[acwr_ev] if acwr_ev else None,
        )
    elif acwr_high and this.easy_rpe is not None and this.easy_rpe >= float(rules["acwr_easy_rpe"]):
        cap_next(
            "A2",
            "early_deload",
            deload_to,
            f"Garmin's ACWR is {health.acwr} (above {rules['acwr_max']}) and your easy runs felt RPE "
            f"{_fmt(this.easy_rpe)} (threshold {rules['acwr_easy_rpe']})." + a2_text,
            "acwr",
            health.acwr,
            rules["acwr_max"],
            also=[{"metric": "easy_rpe_mean", "value": this.easy_rpe, "threshold": rules["acwr_easy_rpe"]}],
        )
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
        metric, value, threshold = (
            ("sharp", True, True)
            if sharp and (pain_max or 0) < int(rules["pain"])
            else ("pain", pain_max, rules["pain"])
        )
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
        "pain_max": pain_max,
        "sharp": sharp,
        "hrv": {"avg_7d": health.hrv_7d, "avg_28d": health.hrv_28d},
        "short_nights": health.short_nights,
        "acwr": health.acwr,
        "flags": list(health.flags),
        "today_level": health.today_level,
        "today_caps": list(health.today_caps),
        "next_week": {"week_start": nxt_start.isoformat(), "planned_km": nxt_km if nxt else None},
    }
    return {"rules_version": REVIEW_RULES_VERSION, "metrics": metrics, "changes": changes}


# --- accepted changes -> a patched version of the stored plan ------------------------------------------------------
#
# The accepted changes patch the stored version the athlete reviewed: every stored session stays as it is (the rest
# of the current week too), and only the sessions a change targets are shortened, dropped or turned into easy runs
# at the bands the stored plan already uses. Nothing is rebuilt from today's numbers.


def overrides_from_echo(items: Any) -> Tuple[pe.Override, ...]:
    """The edits of a PlanInputs.echo()'s "overrides" list. Raises ValueError, KeyError or TypeError when they
    are not an echo."""

    def day(value: Any) -> Optional[dt.date]:
        return dt.date.fromisoformat(str(value)) if value else None

    overrides = []
    for o in items or []:
        weekday = o.get("weekday")
        km_value = o.get("km")
        overrides.append(
            pe.Override(
                kind=str(o["kind"]),
                key=str(o.get("key") or ""),
                date=day(o.get("date")),
                date_b=day(o.get("date_b")),
                week_start=day(o.get("week_start")),
                km=float(km_value) if km_value is not None else None,
                weekday=pe.WEEKDAYS.index(weekday) if isinstance(weekday, str) else None,
                # v4 (step E): a bike or swim plan's edit (its sport, minutes or metres)
                sport=str(o["sport"]) if o.get("sport") else None,
                minutes=float(o["minutes"]) if o.get("minutes") is not None else None,
                m=float(o["m"]) if o.get("m") is not None else None,
            )
        )
    return tuple(overrides)


def inputs_from_echo(echo: Mapping[str, Any]) -> pe.PlanInputs:
    """PlanInputs from PlanInputs.echo() (a stored version's inputs). Raises ValueError or KeyError when the
    stored inputs are not an echo."""

    def day(value: Any) -> Optional[dt.date]:
        return dt.date.fromisoformat(str(value)) if value else None

    overrides = overrides_from_echo(echo.get("overrides"))
    goal = echo.get("goal_time_s")
    course = echo.get("course_id")
    # v4 (step C): the swim inputs the echo lists when they are not their defaults
    swim: Dict[str, Any] = {}
    if echo.get("swim_days") is not None:
        swim["swim_days"] = tuple(pe.WEEKDAYS.index(d) for d in echo["swim_days"])
    if echo.get("long_swim_day") is not None:  # listed only when given (a Sunday too, 1.2 F6)
        swim["long_swim_day"] = pe.WEEKDAYS.index(str(echo["long_swim_day"]))
        swim["long_swim_day_given"] = True
    if echo.get("swim_quality") is not None:
        swim["swim_quality"] = int(echo["swim_quality"])
    if echo.get("max_long_swim_m") is not None:
        swim["max_long_swim_m"] = float(echo["max_long_swim_m"])
    if echo.get("swim_threshold_s") is not None:
        swim["swim_threshold_s"] = float(echo["swim_threshold_s"])
    if echo.get("pool_length_m") is not None:
        swim["pool_length_m"] = float(echo["pool_length_m"])
    # v4 (step D): the triathlon inputs, each echoed only when given
    legs = echo.get("legs_m")
    tri: Dict[str, Any] = {
        "tri_preset": str(echo["tri_preset"]) if echo.get("tri_preset") is not None else None,
        "legs_m": (float(legs[0]), float(legs[1]), float(legs[2])) if legs is not None else None,
        "brick_day": pe.WEEKDAYS.index(str(echo["brick_day"])) if echo.get("brick_day") is not None else None,
    }
    # 1.2.2: a fitness plan's echo has no race field (plan_fitness.echo): its own fields stand in for them
    fit = plan_fitness.echo_fields(echo) if echo.get("goal") == plan_fitness.GOAL else {}
    return pe.PlanInputs(
        race_date=fit.pop("race_date") if fit else dt.date.fromisoformat(str(echo["race_date"])),
        race_distance=str(fit.pop("race_distance") if fit else echo["race_distance"]),
        goal_time_s=int(goal) if goal is not None else None,
        b_races=tuple(
            pe.BRace(dt.date.fromisoformat(str(b["date"])), str(b["kind"])) for b in echo.get("b_races") or []
        ),
        run_days=tuple(pe.WEEKDAYS.index(d) for d in echo["run_days"]),
        rest_days=tuple(pe.WEEKDAYS.index(d) for d in echo["rest_days"]),
        long_run_day=pe.WEEKDAYS.index(str(echo["long_run_day"])),
        # (a fitness plan without runs echoes neither: plan_fitness.echo)
        quality_per_week=plan_fitness.run_quality_from_echo(echo) if fit else int(echo["quality_per_week"]),
        max_long_km=float(echo["max_long_km"] if "max_long_km" in echo or not fit else plan_fitness.RUN_LONG_MAX_KM),
        blocked_dates=tuple(dt.date.fromisoformat(str(d)) for d in echo.get("blocked_dates") or []),
        overrides=tuple(overrides),
        long_share=float(echo.get("long_share", 0.5)),
        course_id=int(course) if course is not None else None,
        easy_band_slowdown=float(echo.get("easy_band_slowdown") or 0.0),
        sport=str(fit.pop("sport") if fit else echo.get("sport") or "run"),
        distance_m=fit.pop("distance_m")
        if fit
        else (float(echo["distance_m"]) if echo.get("distance_m") is not None else None),
        plan_sports=tuple(str(x) for x in echo.get("plan_sports") or ()),
        bike_days=tuple(pe.WEEKDAYS.index(d) for d in echo.get("bike_days") or ()),
        long_ride_day=pe.WEEKDAYS.index(str(echo["long_ride_day"])) if echo.get("long_ride_day") else None,
        bike_quality=int(echo["bike_quality"]) if echo.get("bike_quality") is not None else None,
        max_long_ride_min=float(echo["max_long_ride_min"]) if echo.get("max_long_ride_min") is not None else None,
        quality_given=tuple(str(x) for x in echo.get("quality_given") or ()),  # 1.2 (F5), only when given
        **swim,
        **tri,
        **fit,
    )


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


def _remake(s: Mapping[str, Any], role: str, meters: float, paces: pe.Paces) -> Dict[str, Any]:
    """Session `s` as `role` over `meters`, at the bands `paces` gives (plan_engine's own session builder)."""
    made = pe.make_session(
        str(s["key"]), dt.date.fromisoformat(str(s["date"])), role, pe.Meters(meters), paces, pe.RULES
    )
    # rule 7's fixed notes after a half-distance triathlon: the first run's stays, the first long run's names
    # its new km (another role drops it)
    note = s.get("note")
    if note == pe.NOTE_SORE:
        made.advice = note
    elif isinstance(note, str) and note and role == "long":
        made.advice = pe.first_long_note(made.distance)
    return pe.session_json(made, paces)


def _totals(week: Dict[str, Any]) -> None:
    runs = _runs(week)
    week["planned_km"] = round(sum(float(s.get("km") or 0.0) for s in runs), 1)
    longs = [float(s.get("km") or 0.0) for s in runs if s.get("role") == "long"]
    week["long_km"] = max(longs) if longs else None
    week["sessions"] = sorted(week.get("sessions") or [], key=lambda s: (str(s.get("date")), str(s.get("key"))))


class _Refused(Exception):
    def __init__(self, rule: str, value: Any, limit: Any) -> None:
        super().__init__(rule)
        self.rule, self.value, self.limit = rule, value, limit


def _week_for(body: Dict[str, Any], start: str, today: dt.date) -> Dict[str, Any]:
    week = _week_of(body, start)
    if week is None or str(week.get("end")) < today.isoformat():
        raise _Refused("past_week", start, today.isoformat())
    return week


def _cap_week(
    body: Dict[str, Any], week: Dict[str, Any], limit_km: float, today: dt.date, done: Optional[Mapping[str, float]]
) -> bool:
    """Cut the week's runs after today to `limit_km` for the whole week, the runs up to today counted as run
    (`done`: the km already run; without it, as planned). Easy runs first, the longest first (dropped below the
    easy minimum), then the long run, then the quality sessions from the last; like plan_engine's week cap."""
    paces = _StoredPaces(_bands(body))
    easy_min = float(pe.RULES["easy_min_km"]) * 1000.0
    fixed = 0.0
    for s in _runs(week):
        if str(s["date"]) < today.isoformat():
            fixed += float(s.get("km") or 0.0) if done is None else float(done.get(str(s["key"]), 0.0))
        elif str(s["date"]) == today.isoformat():
            fixed += float(s.get("km") or 0.0)
    limit = limit_km * 1000.0 - fixed * 1000.0
    changed = False
    for _ in range(40):
        future = [s for s in _runs(week) if str(s["date"]) > today.isoformat()]
        total = sum(float(s.get("km") or 0.0) * 1000.0 for s in future)
        if total <= max(limit, 0.0) + 50.0:
            break
        excess = total - max(limit, 0.0)
        easies = [s for s in future if s.get("role") in EASY_ROLES]
        longs = [s for s in future if s.get("role") == "long"]
        quality = [s for s in future if s.get("role") in pe.QUALITY_ROLES]
        pick = (
            max(easies, key=lambda x: (float(x.get("km") or 0.0), str(x["key"])))
            if easies
            else longs[0]
            if longs
            else quality[-1]
            if quality
            else None
        )
        if pick is None:
            break
        sessions = week["sessions"]
        new_m = _floor_m(float(pick.get("km") or 0.0) * 1000.0 - excess)
        if pick.get("role") in pe.QUALITY_ROLES or new_m < easy_min:
            sessions.remove(pick)
        else:
            sessions[sessions.index(pick)] = _remake(pick, str(pick["role"]), new_m, paces)
        changed = True
    _totals(week)
    return changed


def stored_inputs(body: Mapping[str, Any]) -> Optional[pe.PlanInputs]:
    """The stored plan's inputs (its echo), or None when they are not an echo (a plan of an older release: the
    plan rules then read the general rules)."""
    raw = body.get("inputs")
    try:
        return inputs_from_echo(raw) if isinstance(raw, Mapping) else None
    except (KeyError, TypeError, ValueError):
        return None


def _keep_long_steps(body: Dict[str, Any], today: dt.date, base: Optional[Mapping[str, Any]] = None) -> bool:
    """After a long run got shorter (or was dropped): each later long run the engine's step rule now holds lower
    (plan_engine.stored_run_steps: the last normal week's long run that counts + 2 km, or a reduced week's under
    the peak one) is cut to its limit, so the shortening never breaks the step further on. Only the weeks `base`
    (the stored plan; default `body` as it was) kept the rule in, and only long runs after today; a limit under the
    easy minimum is left (the check then refuses the change). Only lowers; True when a run changed."""
    inputs = stored_inputs(body)
    kept = set(pe.stored_run_steps(base if base is not None else body, inputs)[0])
    easy_min = float(pe.RULES["easy_min_km"])
    changed = False
    for _ in range(len(_weeks(body)) + 1):
        problems = pe.stored_run_steps(body, inputs)[0]
        cut = False
        for start, (_long, limit) in sorted(problems.items()):
            week = _week_of(body, start)
            longs = [s for s in _runs(week or {}) if s.get("role") == "long" and str(s.get("date")) > today.isoformat()]
            km_limit = _floor_m(limit) / 1000.0
            if start in kept or not longs or km_limit < easy_min:
                continue
            long = max(longs, key=lambda s: float(s.get("km") or 0.0))
            cut = _cap_run(body, str(long["date"]), km_limit) or cut
            break  # the next week's limit counts from this one: the chain again
        if not cut:
            break
        changed = True
    return changed


def _cap_run(body: Dict[str, Any], day: str, km: float) -> bool:
    for w in _weeks(body):
        for s in _runs(w):
            if (
                str(s.get("date")) == day
                and s.get("role") in ("easy", "strides", "long")
                and km < float(s.get("km") or 0.0) - EPS_KM
            ):
                if km < float(pe.RULES["easy_min_km"]):
                    raise _Refused("easy_min_km", km, float(pe.RULES["easy_min_km"]))
                w["sessions"][w["sessions"].index(s)] = _remake(
                    s, str(s["role"]), _floor_m(km * 1000.0), _StoredPaces(_bands(body))
                )
                _totals(w)
                return True
    return False


def _make_easy(body: Dict[str, Any], week: Dict[str, Any], s: Dict[str, Any]) -> None:
    week["sessions"][week["sessions"].index(s)] = _remake(
        s, "easy", float(s.get("km") or 0.0) * 1000.0, _StoredPaces(_bands(body))
    )
    _totals(week)


def _long_time_cap(body: Mapping[str, Any], paces: pe.Paces) -> Optional[float]:
    """The longest long run (m, 100 m down) whose minutes at the slow edge of `paces`' long band, as the answer
    shows it (whole seconds per km), stay within the plan's long_max_s (3 h; a 10K 1:45, a 5K 1:30): plan_engine's
    long_time_cap on the stored bands. None without a long band."""
    band = paces.band("long")
    if band is None or band[0] <= 0:
        return None
    try:
        rules = pe.rules_for(pe.RULES, inputs_from_echo(body.get("inputs") or {}))
    except (KeyError, TypeError, ValueError):
        rules = pe.RULES
    slow = float(band[0])
    pace_s = max(1000.0 / slow, float(round(1000.0 / slow)))
    return _floor_m(float(rules["long_max_s"]) * 1000.0 / pace_s)


def _slow_down(body: Dict[str, Any], slowdown: float, today: dt.date) -> bool:
    inputs = body.setdefault("inputs", {})
    current = float(inputs.get("easy_band_slowdown") or 0.0)
    target = min(MAX_EASY_BAND_SLOWDOWN, float(slowdown))
    if target <= current + 1e-9:
        return False
    paces = _StoredPaces(_bands(body), (1 - target) / (1 - current))
    mid = paces.mid("easy")
    # An easy run stays under easy_max_min at the slower band (plan_engine's own cap), so the daily report
    # still reads it as easy, not long.
    cap = _floor_m(mid * float(pe.RULES["easy_max_min"]) * 60.0) if mid is not None else None
    long_cap = _long_time_cap(body, paces)
    for w in _weeks(body):
        for s in _runs(w):
            if str(s["date"]) > today.isoformat() and s.get("role") in ("easy", "strides", "long"):
                meters = float(s.get("km") or 0.0) * 1000.0
                if s.get("role") == "easy" and cap is not None and meters > cap:
                    meters = cap
                if s.get("role") == "long" and long_cap is not None and meters > long_cap:
                    meters = long_cap
                new = _remake(s, str(s["role"]), meters, paces)
                if s.get("role") == "strides":
                    # the timed jogs cover less ground at the slower band and the easy part is rounded down to
                    # 100 m: give that 100 m back when it keeps the stored distance (never longer), so strides
                    # at the easy minimum stay at it
                    more = _remake(s, "strides", meters + 100.0, paces)
                    if (
                        float(new["km"]) < float(s.get("km") or 0.0)
                        and abs(float(more["km"]) - float(s.get("km") or 0.0)) < 1e-9
                    ):
                        new = more
                w["sessions"][w["sessions"].index(s)] = new
        _totals(w)
    inputs["easy_band_slowdown"] = round(target, 3)
    return True


def _apply_edit(
    body: Dict[str, Any],
    e: Mapping[str, Any],
    today: dt.date,
    done: Optional[Mapping[str, float]],
    stored: Optional[Mapping[str, Any]] = None,
    caps: Optional[Dict[str, float]] = None,
) -> bool:
    """Apply one edit to `body` in place; True when it changed a session. Raises _Refused. A cut_week share is
    of the week's km in `stored` (the version reviewed, default `body`), so two cuts of one week keep the lower
    in either order. caps: week start -> the km a cap_week or cut_week that changed the week cut it to."""
    op = e.get("op")
    if e.get("sport") not in (None, "run"):  # v4: an edit of the rides or the swims, in their own unit
        return _apply_sport_edit(body, e, today, done, stored, caps)
    if op == "easy_band":
        return _slow_down(body, float(e["slowdown"]), today)
    if op == "easy_day":
        day = str(e["date"])
        if day < today.isoformat():
            raise _Refused("past_day", day, today.isoformat())
        for w in _weeks(body):
            for s in _runs(w):
                if str(s.get("date")) == day and s.get("role") in pe.QUALITY_ROLES:
                    _make_easy(body, w, s)
                    return True
        return False
    if op == "easy_long_day":  # A8 (v2): the long run that day becomes an easy run of at most the easy cap
        day = str(e["date"])
        if day < today.isoformat():
            raise _Refused("past_day", day, today.isoformat())
        for w in _weeks(body):
            for s in _runs(w):
                if str(s.get("date")) == day and s.get("role") == "long":
                    meters = _easy_long_m(body, float(s.get("km") or 0.0))
                    w["sessions"][w["sessions"].index(s)] = _remake(s, "easy", meters, _StoredPaces(_bands(body)))
                    _totals(w)
                    _keep_long_steps(body, today, stored)
                    return True
        return False
    if op not in ("cap_week", "cut_week", "cap_long", "easy_quality"):
        raise _Refused("unknown_edit", op, None)
    week = _week_for(body, str(e.get("week_start")), today)
    if op in ("cap_week", "cut_week"):
        if op == "cap_week":
            limit = float(e["km"])
        else:
            base = _week_of(stored, str(e.get("week_start"))) if stored is not None else None
            limit = float((base or week).get("planned_km") or 0.0) * (1 - float(e["share"]))
        long_before = [s for s in _runs(week) if s.get("role") == "long"]
        changed = _cap_week(body, week, round(limit, 1), today, done)
        if changed and caps is not None:
            start = str(week.get("start"))
            caps[start] = min(caps.get(start, round(limit, 1)), round(limit, 1))
        if changed and long_before != [s for s in _runs(week) if s.get("role") == "long"]:
            _keep_long_steps(body, today, stored)
        return changed
    if op == "cap_long":
        long = next((s for s in _runs(week) if s.get("role") == "long" and str(s["date"]) > today.isoformat()), None)
        if long is None or float(e["km"]) >= float(long.get("km") or 0.0) - EPS_KM:
            return False
        changed = _cap_run(body, str(long["date"]), float(e["km"]))
        return _keep_long_steps(body, today, stored) or changed
    changed = False
    for s in list(_runs(week)):
        if s.get("role") in pe.QUALITY_ROLES and str(s["date"]) > today.isoformat():
            _make_easy(body, week, s)
            changed = True
    return changed


def _hard_days(plan: Mapping[str, Any], after: dt.date) -> Set[str]:
    return {
        str(s.get("date"))
        for w in _weeks(plan)
        for s in _runs(w)
        if s.get("hard_or_long", s.get("role") in pe.HARD_ROLES) and str(s.get("date")) > after.isoformat()
    }


def _by_date(plan: Mapping[str, Any], after: dt.date) -> Dict[str, Tuple[float, Optional[float], int]]:
    """Calendar week (Monday) -> (km of runs after `after`, the long run's km, quality sessions)."""
    out: Dict[str, Tuple[float, Optional[float], int]] = {}
    for w in _weeks(plan):
        for s in _runs(w):
            if str(s.get("date")) <= after.isoformat():
                continue
            monday = pe.monday(dt.date.fromisoformat(str(s["date"]))).isoformat()
            total, long, quality = out.get(monday, (0.0, None, 0))
            km = float(s.get("km") or 0.0)
            if s.get("role") == "long":
                long = max(long or 0.0, km)
            out[monday] = (total + km, long, quality + (1 if s.get("role") in pe.QUALITY_ROLES else 0))
    return out


def no_raise(base: Mapping[str, Any], new: Mapping[str, Any], today: dt.date) -> List[str]:
    """Problems when `new` has more load than `base` after today: a calendar week with more km, a longer long
    run or more quality sessions, or a hard-or-long day `base` does not have. Empty: it only holds or
    reduces."""
    problems = []
    a, b = _by_date(base, today), _by_date(new, today)
    for monday, (km, long, quality) in sorted(b.items()):
        km0, long0, quality0 = a.get(monday, (0.0, None, 0))
        if km > km0 + EPS_KM:
            problems.append(f"week of {monday}: {round(km, 1)} km > {round(km0, 1)} km")
        if long is not None and long > (long0 or 0.0) + EPS_KM:
            problems.append(f"week of {monday}: long run {long} km > {long0} km")
        if quality > quality0:
            problems.append(f"week of {monday}: {quality} quality sessions > {quality0}")
    extra = sorted(_hard_days(new, today) - _hard_days(base, today))
    if extra:
        problems.append("new hard or long days: " + ", ".join(extra[:5]))
    return problems


ProblemKey = Tuple[str, str]  # (rule, the week start or the session date it is in)
RUN_RULES = ("long_step", "easy_min_km", "easy_share")


def rule_problems(body: Mapping[str, Any]) -> Dict[ProblemKey, str]:
    """The plan rules a patch that only shortens, drops or eases sessions can break, checked on the stored session
    JSON by the planners' own rules (plan_engine.stored_run_problems, plan_ride.stored_ride_problems,
    plan_swim.stored_swim_problems; review 1.2.4: the review's own copies disagreed with the engine on 6 of the 19
    golden plans), week by week: {(rule, week start or date): detail}. The runs' rules are long_step, easy_min_km
    and easy_share; a ride's and a swim's are named after the sport (bike_long_step, swim_session_min, ...)."""
    import plan_ride
    import plan_swim

    out: Dict[ProblemKey, str] = {}
    for sport in plan_sports_of(body):
        if sport == "run":
            found = pe.stored_run_problems(body, stored_inputs(body))
        elif sport == "bike":
            found = {f"bike_{k}": v for k, v in plan_ride.stored_ride_problems(body).items()}
        else:
            found = {f"swim_{k}": v for k, v in plan_swim.stored_swim_problems(body).items()}
        for rule, items in found.items():
            for key, detail in items.items():
                out[(rule, key)] = detail
    return out


def _later_keys(body: Mapping[str, Any], sport: str, today: dt.date) -> Set[str]:
    """The week starts with a session of `sport` after today, and the dates after today."""
    out: Set[str] = set()
    for w in _weeks(body):
        own = _runs(w) if sport == "run" else _sport_sessions(w, sport)
        for s in own:
            if str(s.get("date")) > today.isoformat():
                out.update({str(w.get("start")), str(s.get("date"))})
    return out


def _joined(problems: Mapping[ProblemKey, str], rules: Iterable[str], later: Set[str]) -> Dict[str, str]:
    grouped: Dict[str, List[str]] = {}
    for (rule, key), detail in sorted(problems.items()):
        if rule in rules and key in later:
            grouped.setdefault(rule, []).append(detail)
    return {k: "; ".join(v[:5]) for k, v in grouped.items()}


def patch_problems(body: Mapping[str, Any], today: dt.date) -> Dict[str, str]:
    """rule_problems of the runs in the weeks with a run after today: {rule: detail} (long_step: a long run over
    the engine's step; easy_min_km: a long run under the easy minimum; easy_share: quality work over 20% of a week's
    time, by distance without paces)."""
    found = {k: v for k, v in rule_problems(body).items() if k[0] in RUN_RULES}
    return _joined(found, RUN_RULES, _later_keys(body, "run", today))


def _review_basis(work: Dict[str, Any], stored: Mapping[str, Any], caps: Mapping[str, float], today: dt.date) -> None:
    """The patched version's plan_basis (what a rebuild grows from, plan_engine.plan_basis): a week the review
    cut counts as planned at its cut size (its base less the km taken off; review_cut_m), and a cap_week or
    cut_week stays with the week (cap_m from the day after cap_from), so a rebuild keeps it and the weeks after
    it never grow from the km it had before the cut."""
    raw = work.get("basis")
    basis: Dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
    raw_weeks = basis.get("weeks")
    weeks: Dict[str, Any] = dict(raw_weeks) if isinstance(raw_weeks, dict) else {}
    before = {str(w.get("start")): w for w in _weeks(stored)}
    for w in _weeks(work):
        start = str(w.get("start"))
        old = before.get(start)
        if old is None:
            continue
        entry: Dict[str, Any] = dict(weeks.get(start) or {})
        planned_before = float(old.get("planned_km") or 0.0)
        removed = (planned_before - float(w.get("planned_km") or 0.0)) * 1000.0
        if removed > EPS_KM * 1000.0:
            entry["review_cut_m"] = float(entry.get("review_cut_m") or 0.0) + removed
            if w.get("kind") == "normal":
                base = entry.get("base_m")
                if isinstance(base, bool) or not isinstance(base, (int, float)):
                    # a plan stored before plan_basis: its target, less what it did not place
                    target = float(w.get("target_km") or 0.0)
                    base = min(target, planned_before + 0.1 * len(_runs(old))) * 1000.0
                # at most the km it has after the cut (what rule 7 or the ACWR cap took off stays no shortfall)
                kept = {str(s.get("key")): float(s.get("km") or 0.0) * 1000.0 for s in _runs(old)}
                raw_built = entry.get("built_m")
                built: Dict[str, Any] = raw_built if isinstance(raw_built, dict) else {}
                no_shortfall = float(entry.get("b_cut_m") or 0.0) + sum(
                    (
                        max(0.0, float(m) - kept.get(str(k), 0.0))
                        for k, m in built.items()
                        if isinstance(m, (int, float)) and not isinstance(m, bool)
                    ),
                    0.0,
                )
                after = float(w.get("planned_km") or 0.0) * 1000.0 + no_shortfall
                entry["base_m"] = max(0.0, min(float(base) - removed, after))
        if start in caps:
            cap = caps[start] * 1000.0
            old_cap = entry.get("cap_m")
            if isinstance(old_cap, (int, float)) and not isinstance(old_cap, bool):
                cap = min(cap, float(old_cap))
            entry.update(cap_m=cap, cap_from=today.isoformat())
        _review_basis_sport(entry, basis, old, w, caps, today)
        if entry:
            weeks[start] = entry
    if weeks:
        basis["weeks"] = weeks
        work["basis"] = basis


def changed_weeks(old: Mapping[str, Any], new: Mapping[str, Any]) -> List[str]:
    """The starts of the weeks whose sessions differ between two versions of a plan."""
    before = {str(w.get("start")): w.get("sessions") for w in _weeks(old)}
    return [str(w.get("start")) for w in _weeks(new) if before.get(str(w.get("start"))) != w.get("sessions")]


def applied_weeks(body: Mapping[str, Any], change_ids: Iterable[str]) -> Dict[str, List[str]]:
    """{change_id: the starts of the weeks it changed} of a patched version (apply_changes' review "weeks"), for
    `change_ids`, so an answer names every week a change alters."""
    review = body.get("review")
    raw = review.get("weeks") if isinstance(review, dict) else None
    weeks: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
    return {c: list(weeks[c]) for c in change_ids if isinstance(weeks.get(c), list)}


def apply_changes(
    body: Mapping[str, Any],
    changes: Sequence[Mapping[str, Any]],
    today: dt.date,
    done: Optional[Mapping[str, float]] = None,
) -> Tuple[Dict[str, Any], List[str], List[Dict[str, Any]], List[str]]:
    """(the stored plan `body` patched with the accepted changes, accepted ids, refused [{change_id, rule,
    value, limit}], applied ids). Each change is tried in order on the plan patched so far: its edits change
    only the sessions after today they target (today's only for an easy_day edit of today); a change whose
    patch breaks a plan rule the stored plan kept (patch_problems) or has more load than the stored plan
    (no_raise: rule raises_load) is undone and refused. Accepted are the applied changes and the ones that
    needed no edit (advice, or the plan already at or below them); applied only those that changed a session.
    A lower cap refused leaves the next one of the same week to apply. The new content_hash covers the patched
    weeks and the inputs (with the easy-band slowdown)."""
    import copy

    stored = dict(body)
    work: Dict[str, Any] = copy.deepcopy(stored)
    before = rule_problems(stored)
    accepted: List[str] = []
    applied: List[str] = []
    refused: List[Dict[str, Any]] = []
    caps: Dict[str, float] = {}
    weeks: Dict[str, List[str]] = {}
    for c in changes:
        cid = str(c["change_id"])
        trial = copy.deepcopy(work)
        trial_caps = dict(caps)
        try:
            changed = False
            for e in c.get("edits") or []:
                changed = _apply_edit(trial, e, today, done, stored, trial_caps) or changed
        except _Refused as exc:
            refused.append({"change_id": cid, "rule": exc.rule, "value": exc.value, "limit": exc.limit})
            continue
        except (KeyError, TypeError, ValueError):
            refused.append({"change_id": cid, "rule": "bad_edit", "value": None, "limit": None})
            continue
        if changed:
            # week by week (review 1.2.4): a rule another week already breaks still holds this one
            new = sorted((k, v) for k, v in rule_problems(trial).items() if k not in before)
            raised = no_raise_all(stored, trial, today)
            if new:
                rule = new[0][0][0]
                refused.append(
                    {
                        "change_id": cid,
                        "rule": rule,
                        "value": "; ".join([v for k, v in new if k[0] == rule][:5]),
                        "limit": "the plan's rules",
                    }
                )
                continue
            if raised:
                refused.append(
                    {"change_id": cid, "rule": "raises_load", "value": raised[0], "limit": "never above the plan"}
                )
                continue
            weeks[cid] = changed_weeks(work, trial)
            work = trial
            caps = trial_caps
            applied.append(cid)
        accepted.append(cid)
    if applied:
        review = dict(work.get("review") or {}) if isinstance(work.get("review"), dict) else {}
        review["rules_version"] = REVIEW_RULES_VERSION
        review["applied"] = list(review.get("applied") or []) + applied
        # every week each change altered: its own target and the later long sessions the step rule held lower
        earlier = review.get("weeks")
        review["weeks"] = {**(earlier if isinstance(earlier, dict) else {}), **weeks}
        work["review"] = review
        _review_basis(work, stored, caps, today)
        work["content_hash"] = pe.content_hash(
            int(work.get("rules_version") or pe.RULES_VERSION), work.get("inputs") or {}, work.get("weeks") or []
        )
    return work, accepted, refused, applied


# --- v4 step E: the review of every sport -------------------------------------------------------------------------
#
# A ride is reviewed in minutes and a swim in metres, by the same rules A1-A8 and the same numbers (REVIEW_RULES):
# the week's due and done volume count only the sessions of that sport, a linked activity counts only when it is of
# the session's sport (a ride indoors or on a trainer is a ride, a pool or open-water swim is a swim; tracking pairs
# them so), and the edits name their sport and take its unit. A4 has no pace band to slow for a ride (targets in %
# FTP or heart-rate zones) or a swim (no easy pace), so it only cuts the next week; A5 compares a ride's average
# power with the planned average of its steps (FTP from the plan, power targets only) and a swim's moving speed with
# the planned distance over the planned time without its rests, and suggests an FTP test or a threshold swim test.
# Pain counts per sport: a pain reported on a ride holds the next week's rides. review_plan() reviews every sport the
# plan schedules (a run-only plan: review_week's answer, unchanged) and labels each change with its sport.

SPORT_UNITS: Dict[str, str] = {"bike": "min", "swim": "m"}
SPORT_FIELD: Dict[str, str] = {"bike": "minutes", "swim": "m"}  # the session JSON's own field for its volume
SPORT_QUALITY: Dict[str, Tuple[str, ...]] = {
    "bike": ("sweetspot", "threshold", "intervals"),
    "swim": ("threshold", "intervals"),
}
SPORT_EASY: Dict[str, Tuple[str, ...]] = {"bike": ("easy",), "swim": ("easy", "technique")}
SPORT_NOUN: Dict[str, Tuple[str, str]] = {"bike": ("ride", "rides"), "swim": ("swim", "swims")}
SPORT_EPS: Dict[str, float] = {"bike": 1.0, "swim": 50.0}  # rounding slack, in the sport's unit
SPORT_ORDER = ("run", "bike", "swim")
ADVICE_RETEST_SPORT: Dict[str, str] = {
    "bike": (
        "An FTP test (Garmin's guided FTP test or a 20-minute test) would update the power targets; the plan "
        "keeps its targets until Garmin reports a new FTP."
    ),
    "swim": (
        "A threshold swim test (for example a timed 1000 m, or 400 m and 200 m time trials) would update the "
        "pace targets; the plan keeps its targets until swim_threshold is given or a rebuild estimates a new "
        "one."
    ),
}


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
    acwr_high = health.acwr is not None and health.acwr > float(rules["acwr_max"])
    acwr_ev = {"metric": "acwr", "value": health.acwr, "threshold": rules["acwr_max"]} if acwr_high else None
    deload_to = this.planned * float(rules["deload_factor"])
    a2_text = f" Next week's {many} become a deload at {{to}} instead of {{frm}}."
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
        cap_next(
            "A2",
            "early_deload",
            deload_to,
            lead + a2_text,
            "hrv_drop_ms",
            drop,
            rules["hrv_drop_ms"],
            also=[acwr_ev] if acwr_ev else None,
        )
    elif "short_nights" in health.flags:
        cap_next(
            "A2",
            "early_deload",
            deload_to,
            f"You had {health.short_nights} nights under 6 h this week (threshold {rules['short_nights']})." + a2_text,
            "short_nights",
            health.short_nights,
            rules["short_nights"],
            also=[acwr_ev] if acwr_ev else None,
        )
    elif acwr_high and this.easy_rpe is not None and this.easy_rpe >= float(rules["acwr_easy_rpe"]):
        cap_next(
            "A2",
            "early_deload",
            deload_to,
            f"Garmin's ACWR is {health.acwr} (above {rules['acwr_max']}) and your easy {many} felt RPE "
            f"{_fmt(this.easy_rpe)} (threshold {rules['acwr_easy_rpe']})." + a2_text,
            "acwr",
            health.acwr,
            rules["acwr_max"],
            also=[{"metric": "easy_rpe_mean", "value": this.easy_rpe, "threshold": rules["acwr_easy_rpe"]}],
        )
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
        metric, value, threshold = (
            ("sharp", True, True)
            if sharp and (pain_max or 0) < int(rules["pain"])
            else ("pain", pain_max, rules["pain"])
        )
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
        "pain_max": pain_max,
        "sharp": sharp,
        "hrv": {"avg_7d": health.hrv_7d, "avg_28d": health.hrv_28d},
        "short_nights": health.short_nights,
        "acwr": health.acwr,
        "flags": list(health.flags),
        "today_level": health.today_level,
        "today_caps": list(health.today_caps),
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


# --- v4 step E: accepted changes to the rides and the swims ----------------------------------------------------------


def _sport_sessions(week: Mapping[str, Any], sport: str) -> List[Dict[str, Any]]:
    return [
        s
        for s in week.get("sessions") or []
        if isinstance(s, dict) and s.get("role") not in ("race", "b_race") and session_sport(s) == sport
    ]


def _sport_totals(week: Dict[str, Any], sport: str) -> None:
    """The week's sports.<sport> planned and long volume after a patch, in the shape the planner wrote: a
    bike-only plan's ride entry is {target_min, planned_min, long_min}; a triathlon or multisport plan's ride
    entry, like every swim entry, is {unit, target, planned, long}. The keys the entry has are the ones
    updated, and no key is added."""
    own = _sport_sessions(week, sport)
    total = sum(amount_of(s, sport) for s in own)
    longs = [amount_of(s, sport) for s in own if s.get("role") == "long"]
    sports = week.get("sports")
    entry = sports.get(sport) if isinstance(sports, dict) else None
    if isinstance(entry, dict):
        planned_key, long_key = ("planned_min", "long_min") if "planned_min" in entry else ("planned", "long")
        entry[planned_key] = int(round(total))
        entry[long_key] = int(round(max(longs))) if longs else None
    week["sessions"] = sorted(week.get("sessions") or [], key=lambda s: (str(s.get("date")), str(s.get("key"))))


class _Remaker:
    """Builds a shorter ride or swim (or an easy one in place of a quality one) with its planner's own session
    builder, at the targets the stored plan uses: a ride's power or heart-rate targets, a swim's pool and
    threshold."""

    def __init__(self, body: Mapping[str, Any], sport: str) -> None:
        import plan_bike
        import plan_swim

        self.sport = sport
        raw = body.get("start")
        start: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
        self.targets = plan_bike.Targets("none")
        self.setup = plan_swim.SwimSetup(25.0, None, None, None)
        if sport == "bike":
            mode = str(start.get("targets") or "")
            if mode not in ("power", "hr", "none"):
                mode = "none"
                for w in _weeks(body):
                    for s in _sport_sessions(w, "bike"):
                        for st, _t in _steps_time(s.get("steps")):
                            if "power_pct" in st:
                                mode = "power"
                            elif "hr_zone" in st and mode != "power":
                                mode = "hr"
            ftp = start.get("ftp_w")
            self.targets = plan_bike.Targets(
                mode, int(ftp) if isinstance(ftp, int) and not isinstance(ftp, bool) else None
            )
            return
        pool_raw = start.get("pool")
        pool: Mapping[str, Any] = pool_raw if isinstance(pool_raw, dict) else {}
        unit_m = plan_swim.YARD_M if pool.get("unit") == "yd" else 1.0
        length = float(pool.get("length") or 25.0) * unit_m
        threshold = None
        text = start.get("swim_threshold")
        if isinstance(text, str) and ":" in text:
            mm, ss = text.split(":", 1)
            secs = int(mm) * 60 + int(ss)
            threshold = 100.0 / secs if secs > 0 else None
        mean = None
        if threshold is None:
            # the recent mean swim speed the stored swims' minutes were estimated at: the middle of the speeds every
            # stored easy, technique and long swim allows with its minutes rounded (each step at its share of the
            # mean speed, the rests as they are)
            of_mean = plan_swim.SWIM_RULES["speed_of_mean"]
            lo, hi = 0.0, float("inf")
            for w in _weeks(body):
                for s in _sport_sessions(w, "swim"):
                    minutes = s.get("minutes")
                    if (
                        s.get("role") not in ("easy", "technique", "long")
                        or not isinstance(minutes, int)
                        or isinstance(minutes, bool)
                        or minutes < 1
                    ):
                        continue
                    work = rest = 0.0
                    for st, t in _steps_time(s.get("steps")):
                        if st.get("type") == "rest":
                            rest += float(st.get("time_s") or 0.0) * t
                        else:
                            work += float(st.get("distance_m") or 0.0) * t / float(of_mean.get(st.get("target"), 1.0))
                    low_s, high_s = (minutes - 0.5) * 60.0 - rest, (minutes + 0.5) * 60.0 - rest
                    if work > 0 and low_s > 0:
                        lo, hi = max(lo, work / high_s), min(hi, work / low_s)
            if 0 < lo <= hi < float("inf"):
                mean = (lo + hi) / 2
        self.setup = plan_swim.SwimSetup(round(length, 2), threshold, "stored" if threshold else None, mean)

    def make(self, s: Mapping[str, Any], role: str, amount: float) -> Optional[Dict[str, Any]]:
        """Session `s` as `role` of at most `amount` (minutes or metres); None when the planner has no such session
        at that size (an easy or long ride under 45 min, a swim under its smallest set or the 1500 m long swim)."""
        import plan_bike
        import plan_swim

        day = dt.date.fromisoformat(str(s["date"]))
        key = str(s["key"])
        if self.sport == "bike":
            br = plan_bike.RULES
            seconds = plan_bike.floor_s(amount * 60.0)
            if role == "easy":
                seconds = min(seconds, float(br["easy_max_s"]))
            if seconds < float(br["easy_min_s"]):
                return None
            return plan_bike.session_json(plan_bike.make_ride(key, day, role, seconds), self.targets)
        sr = plan_swim.swim_rules(pe.RULES)
        size_u = plan_swim._units(amount + 0.5, self.setup)  # a stored "m" is rounded to the metre
        if size_u <= 0:
            return None
        steps: Optional[Tuple[pe.Step, ...]]
        if role == "long":
            meters = plan_swim._m(size_u, self.setup)
            steps = (
                (plan_swim._st("interval", size_u, self.setup, "long"),)
                if meters >= float(sr["long_min_m"]) - 1.0
                else None
            )
        elif role == "technique":
            steps = plan_swim.technique_steps(size_u, self.setup, pe.RULES)
        else:
            steps = plan_swim.easy_steps(size_u, self.setup, pe.RULES)
            if steps is None:
                steps = plan_swim.technique_steps(size_u, self.setup, pe.RULES)
                role = "technique" if steps else role
            else:
                role = "easy"
        if not steps:
            return None
        out = plan_swim.session_json(plan_swim.make_swim(day, role, steps, key), self.setup, pe.RULES)
        # the smallest swim (sport_patch_problems' slack: a yard pool's sets round down in yards)
        return out if amount_of(out, "swim") >= float(sr["session_min_m"]) - 101.0 else None


def sport_steps(body: Mapping[str, Any], sport: str) -> Tuple[Dict[str, Tuple[float, float]], Dict[str, float]]:
    """The engine's long-session step on a stored plan's rides or swims (plan_ride.stored_ride_steps,
    plan_swim.stored_swim_steps): (problems {week start: (long, limit)}, limits), in minutes or metres."""
    import plan_ride
    import plan_swim

    if sport == "bike":
        problems, limits = plan_ride.stored_ride_steps(body)
        return ({k: (a / 60.0, b / 60.0) for k, (a, b) in problems.items()}, {k: v / 60.0 for k, v in limits.items()})
    return plan_swim.stored_swim_steps(body)


def _sport_long_steps(
    body: Dict[str, Any], sport: str, today: dt.date, base: Optional[Mapping[str, Any]] = None
) -> bool:
    """_keep_long_steps for the rides or swims: each later long session the engine's step rule now holds lower
    (sport_steps: the last normal week's long session that counts + 20 min or + 400 m; rule 7's holds around a B
    race are no reference, rules v5) is built shorter at its limit, in the weeks `base` (the stored plan; default
    `body` as it was) kept the rule in, after today. One that cannot be built shorter stays (the check then refuses
    the change). Only lowers; True when a session changed."""
    kept = set(sport_steps(base if base is not None else body, sport)[0])
    remaker: Optional[_Remaker] = None
    changed = False
    for _ in range(len(_weeks(body)) + 1):
        cut = False
        for start, (_long, limit) in sorted(sport_steps(body, sport)[0].items()):
            week = _week_of(body, start)
            longs = [
                s
                for s in _sport_sessions(week or {}, sport)
                if s.get("role") == "long" and str(s.get("date")) > today.isoformat()
            ]
            if start in kept or week is None or not longs:
                continue
            s = max(longs, key=lambda x: amount_of(x, sport))
            remaker = remaker or _Remaker(body, sport)
            new = remaker.make(s, "long", limit)
            if new is not None and amount_of(new, sport) < amount_of(s, sport):
                week["sessions"][week["sessions"].index(s)] = new
                _sport_totals(week, sport)
                cut = True
            break  # the next week's limit counts from this one: the chain again
        if not cut:
            break
        changed = True
    return changed


def _sport_cap_week(
    body: Dict[str, Any],
    week: Dict[str, Any],
    sport: str,
    limit: float,
    today: dt.date,
    done: Optional[Mapping[str, float]],
) -> bool:
    """_cap_week for one sport in its unit: the sessions up to today count as done (`done`; without it as
    planned), then the easy sessions after today get shorter first (the longest first; dropped under the
    planner's smallest), then the long one, then the quality ones are dropped from the last."""
    remaker = _Remaker(body, sport)
    eps = SPORT_EPS[sport]
    fixed = 0.0
    for s in _sport_sessions(week, sport):
        if str(s["date"]) < today.isoformat():
            fixed += amount_of(s, sport) if done is None else float(done.get(str(s["key"]), 0.0))
        elif str(s["date"]) == today.isoformat():
            fixed += amount_of(s, sport)
    rest = max(limit - fixed, 0.0)
    changed = False
    for _ in range(40):
        future = [s for s in _sport_sessions(week, sport) if str(s["date"]) > today.isoformat()]
        total = sum(amount_of(s, sport) for s in future)
        if total <= rest + eps:
            break
        excess = total - rest
        easies = [s for s in future if s.get("role") in SPORT_EASY[sport]]
        longs = [s for s in future if s.get("role") == "long"]
        quality = [s for s in future if s.get("role") in SPORT_QUALITY[sport]]
        pick = (
            max(easies, key=lambda x: (amount_of(x, sport), str(x["key"])))
            if easies
            else longs[0]
            if longs
            else quality[-1]
            if quality
            else None
        )
        if pick is None:
            break
        sessions = week["sessions"]
        new = (
            None
            if pick.get("role") in SPORT_QUALITY[sport]
            else remaker.make(pick, str(pick["role"]), amount_of(pick, sport) - excess)
        )
        if new is None or amount_of(new, sport) >= amount_of(pick, sport):
            sessions.remove(pick)
        else:
            sessions[sessions.index(pick)] = new
        changed = True
    _sport_totals(week, sport)
    return changed


def _sport_easy(body: Dict[str, Any], week: Dict[str, Any], s: Dict[str, Any], sport: str) -> None:
    """A quality ride or swim becomes an easy one of at most its length (dropped when none fits)."""
    new = _Remaker(body, sport).make(s, "easy", amount_of(s, sport))
    if new is None or amount_of(new, sport) > amount_of(s, sport):
        week["sessions"].remove(s)
    else:
        week["sessions"][week["sessions"].index(s)] = new
    _sport_totals(week, sport)


def _apply_sport_edit(
    body: Dict[str, Any],
    e: Mapping[str, Any],
    today: dt.date,
    done: Optional[Mapping[str, float]],
    stored: Optional[Mapping[str, Any]] = None,
    caps: Optional[Dict[str, float]] = None,
) -> bool:
    """_apply_edit for an edit of the rides or the swims (its "sport"; amounts in that sport's unit). caps: a
    cap_week or cut_week that changed the week records its cap under sport_cap_key (_review_basis stores it)."""
    sport = str(e.get("sport"))
    if sport not in SPORT_UNITS:
        raise _Refused("unknown_sport", sport, None)
    op = e.get("op")
    quality = SPORT_QUALITY[sport]
    if op == "easy_day":
        day = str(e["date"])
        if day < today.isoformat():
            raise _Refused("past_day", day, today.isoformat())
        for w in _weeks(body):
            for s in _sport_sessions(w, sport):
                if str(s.get("date")) == day and s.get("role") in quality:
                    _sport_easy(body, w, s, sport)
                    return True
        return False
    if op not in ("cap_week", "cut_week", "cap_long", "easy_quality"):
        raise _Refused("unknown_edit", op, None)
    week = _week_for(body, str(e.get("week_start")), today)
    if op in ("cap_week", "cut_week"):
        if op == "cap_week":
            limit = float(e["amount"])
        else:
            base = _week_of(stored, str(e.get("week_start"))) if stored is not None else None
            limit = sum(amount_of(s, sport) for s in _sport_sessions(base or week, sport)) * (1 - float(e["share"]))
        longs_before = [s for s in _sport_sessions(week, sport) if s.get("role") == "long"]
        changed = _sport_cap_week(body, week, sport, limit, today, done)
        if changed and caps is not None:
            key = sport_cap_key(sport, str(week.get("start")))
            caps[key] = min(caps.get(key, limit), limit)
        if changed and longs_before != [s for s in _sport_sessions(week, sport) if s.get("role") == "long"]:
            _sport_long_steps(body, sport, today, stored)
        return changed
    if op == "cap_long":
        long = next(
            (s for s in _sport_sessions(week, sport) if s.get("role") == "long" and str(s["date"]) > today.isoformat()),
            None,
        )
        amount = float(e["amount"])
        if long is None or amount >= amount_of(long, sport) - SPORT_EPS[sport]:
            return False
        new = _Remaker(body, sport).make(long, "long", amount)
        if new is None:
            raise _Refused(f"{sport}_long_min", amount, "the planner's shortest long session")
        week["sessions"][week["sessions"].index(long)] = new
        _sport_totals(week, sport)
        _sport_long_steps(body, sport, today, stored)
        return True
    changed = False
    for s in list(_sport_sessions(week, sport)):
        if s.get("role") in quality and str(s["date"]) > today.isoformat():
            _sport_easy(body, week, s, sport)
            changed = True
    return changed


def sport_cap_key(sport: str, start: str) -> str:
    """apply_changes' caps key of a ride or swim cap of the week starting `start` (a run cap's key is `start`)."""
    return f"{sport}@{start}"


def _review_basis_sport(
    entry: Dict[str, Any],
    basis: Mapping[str, Any],
    old: Mapping[str, Any],
    week: Mapping[str, Any],
    caps: Mapping[str, float],
    today: dt.date,
) -> None:
    """_review_basis for a bike or swim plan (a plan_basis of that sport alone): the week's accepted cap of the
    rides or swims (pso.review_cap_keys: the cap in minutes or metres, the review day; the lower of an earlier
    cap and this one), so a rebuild keeps it on the days after the review day; and a swim week's base at its cut
    size (base_m less the metres the review took off, at most the metres left), so the weeks after it grow from
    the week as cut (a bike plan's rebuilt weeks grow from the recorded rides)."""
    sport = basis.get("sport")
    if sport not in SPORT_UNITS or "by_sport" in basis:
        return
    key = sport_cap_key(str(sport), str(week.get("start")))
    if key in caps:
        cap_key, from_key = pso.review_cap_keys(str(sport))
        cap = float(caps[key])
        old_cap = entry.get(cap_key)
        if isinstance(old_cap, (int, float)) and not isinstance(old_cap, bool):
            cap = min(cap, float(old_cap))
        entry.update({cap_key: cap, from_key: today.isoformat()})
    base = entry.get("base_m")
    if (
        sport == "swim"
        and week.get("kind") == "normal"
        and isinstance(base, (int, float))
        and not isinstance(base, bool)
    ):
        after = sum(amount_of(s, "swim") for s in _sport_sessions(week, "swim"))
        removed = sum(amount_of(s, "swim") for s in _sport_sessions(old, "swim")) - after
        if removed > EPS_KM * 1000.0:  # as a run week's: at most the metres it has after the cut
            entry["base_m"] = max(0.0, min(float(base) - removed, after))


def sport_patch_problems(body: Mapping[str, Any], sport: str, today: dt.date) -> Dict[str, str]:
    """patch_problems for the rides or swims, in the weeks with one after today: {<sport>_long_step,
    <sport>_session_min, <sport>_easy_share: detail} (the engine's long-session step, a session under the planner's
    smallest, quality work above the sport's share of a week: a ride's time 20%, a swim's metres 30%)."""
    rules = tuple(f"{sport}_{k}" for k in ("long_step", "session_min", "easy_share"))
    found = {k: v for k, v in rule_problems(body).items() if k[0] in rules}
    return _joined(found, rules, _later_keys(body, sport, today))


def all_patch_problems(body: Mapping[str, Any], today: dt.date) -> Dict[str, str]:
    """patch_problems and, for a plan with rides or swims, sport_patch_problems of each (a run-only plan: exactly
    patch_problems)."""
    out = patch_problems(body, today)
    for sport in plan_sports_of(body):
        if sport in SPORT_UNITS:
            out.update(sport_patch_problems(body, sport, today))
    return out


def sport_no_raise(base: Mapping[str, Any], new: Mapping[str, Any], today: dt.date, sport: str) -> List[str]:
    """no_raise for the rides or swims, in their unit: a calendar week with more volume, a longer long session or
    more quality sessions after today, or a hard-or-long day of that sport `base` does not have."""

    def by_week(plan: Mapping[str, Any]) -> Tuple[Dict[str, Tuple[float, Optional[float], int]], Set[str]]:
        weeks: Dict[str, Tuple[float, Optional[float], int]] = {}
        hard: Set[str] = set()
        for w in _weeks(plan):
            for s in _sport_sessions(w, sport):
                if str(s.get("date")) <= today.isoformat():
                    continue
                monday = pe.monday(dt.date.fromisoformat(str(s["date"]))).isoformat()
                total, long, quality = weeks.get(monday, (0.0, None, 0))
                amount = amount_of(s, sport)
                if s.get("role") == "long":
                    long = max(long or 0.0, amount)
                weeks[monday] = (total + amount, long, quality + (1 if s.get("role") in SPORT_QUALITY[sport] else 0))
                if s.get("hard_or_long", s.get("role") in pe.HARD_ROLES):
                    hard.add(str(s.get("date")))
        return weeks, hard

    (a, hard_a), (b, hard_b) = by_week(base), by_week(new)
    problems = []
    eps = 0.05
    noun, nouns = SPORT_NOUN[sport]
    for monday, (amount, long, quality) in sorted(b.items()):
        amount0, long0, quality0 = a.get(monday, (0.0, None, 0))
        if amount > amount0 + eps:
            problems.append(f"week of {monday}: {_fmt_u(amount, sport)} of {nouns} > {_fmt_u(amount0, sport)}")
        if long is not None and long > (long0 or 0.0) + eps:
            problems.append(f"week of {monday}: long {noun} {_fmt_u(long, sport)} > {_fmt_u(long0 or 0.0, sport)}")
        if quality > quality0:
            problems.append(f"week of {monday}: {quality} quality {nouns} > {quality0}")
    extra = sorted(hard_b - hard_a)
    if extra:
        problems.append(f"new hard or long {noun} days: " + ", ".join(extra[:5]))
    return problems


def no_raise_all(base: Mapping[str, Any], new: Mapping[str, Any], today: dt.date) -> List[str]:
    """no_raise and, for a plan with rides or swims, sport_no_raise of each (a run-only plan: exactly no_raise)."""
    out = no_raise(base, new, today)
    for sport in plan_sports_of(base):
        if sport in SPORT_UNITS:
            out += sport_no_raise(base, new, today, sport)
    return out
