"""Store access, best effort: refresh_plan and refresh_links, and what the status reports read (today_plan,
the pain behind the pain cap, plan_context, week_counts, stored_links)."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import plan_store as ps
import status_common as sc

from plan_tracking.config import DONE, FIRST_ROLES, MOVED, PAIN_CAP, PARTIAL, SPORT, UNTRACKED_ROLES, _soft
from plan_tracking.links import (
    _READ,
    _int_id,
    _not_before,
    _today,
    compute_links,
    garmin_links,
    normalize_activities,
    plan_sessions,
    whole_from,
)


# --- store access (best effort) ---------------------------------------------------------------------------------


class PlanState:
    """One read of the tracked plan: the plan row, its sessions and its stored links by key; its feedback rows
    once a reader has read them (_feedback_rows: None until then), so one report reads them once."""

    __slots__ = ("plan", "sessions", "rows", "feedback")

    def __init__(self, plan: Dict[str, Any], sessions: List[Dict[str, Any]], rows: Dict[str, Dict[str, Any]]):
        self.plan, self.sessions, self.rows = plan, sessions, rows
        self.feedback: Optional[List[Dict[str, Any]]] = None


# Readers' default: read the plan state from the store (no state handed over).


def refresh_plan(
    store: ps.PlanStore,
    plan: Mapping[str, Any],
    activities: Any,
    scheduled: Any,
    *,
    first: dt.date,
    last: dt.date,
    tz: Optional[dt.tzinfo] = None,
    today: Optional[dt.date] = None,
    rows: Optional[List[Dict[str, Any]]] = None,
    cut: bool = False,
) -> List[Dict[str, Any]]:
    """Match one stored plan (tracked_plan's row) against Garmin activities covering first..last and store
    the links; returns them. activities None: the activity search failed, so nothing is settled missed or
    replaced (Garmin's own links and the stored links still count). cut: the list is one full newest-first
    page that may lack the oldest days (nothing is settled from them). today: the local date (default: now
    in tz). rows: the plan's stored links when already read. Raises plan_store errors (refresh_links is the
    never-raising form)."""
    zone = tz or sc.zone()
    version_row = plan.get("version_row") or {}
    sessions = plan_sessions(version_row.get("body"))
    if not sessions:
        return []
    acts = normalize_activities(activities, zone)
    whole = dt.date.max if activities is None else whole_from(acts, cut)
    links = compute_links(
        sessions,
        store.links(plan["plan_id"]) if rows is None else rows,
        acts,
        garmin_links(scheduled),
        first=first,
        last=last,
        not_before=_not_before(plan, zone),
        today=today or _today(zone),
        whole_from=whole,
    )
    if links:
        store.save_links(plan["plan_id"], int(version_row.get("version") or plan["current_version"]), links)
    return links


def refresh_links(
    store: Optional[ps.PlanStore],
    account_fp: Optional[str],
    day: dt.date,
    activities: Any,
    scheduled: Any,
    *,
    first: Optional[dt.date] = None,
    last: Optional[dt.date] = None,
    tz: Optional[dt.tzinfo] = None,
    today: Optional[dt.date] = None,
    cut: bool = False,
) -> Optional[PlanState]:
    """Refresh the tracked plan's links from Garmin activities covering first..last (default: the day
    before `day` and `day`, as get_daily_status reads them; None: the search failed, and cut: a full page,
    as refresh_plan) and calendar entries (ds.schedule_entries, may be None). Returns the plan state with the links as refreshed (for the readers' state=), the state as
    read when the refresh failed after reading it, or None (no plan, or it could not be read). Best effort:
    never raises."""
    if store is None or not account_fp:
        return None
    state = None
    try:
        state = _plan_state(store, account_fp)
        if state is None:
            return None
        links = refresh_plan(
            store,
            state.plan,
            activities,
            scheduled,
            first=first or day - dt.timedelta(days=1),
            last=last or day,
            tz=tz,
            today=today,
            rows=list(state.rows.values()),
            cut=cut,
        )
        for link in links:
            row = dict(state.rows.get(link["workout_key"]) or {"state": ps.LOCAL_STATE, "garmin_workout_id": None})
            row.update(link)
            state.rows[link["workout_key"]] = row
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: the plan links were not refreshed", exc)
    return state


def _plan_state(store: Optional[ps.PlanStore], account_fp: Optional[str]) -> Optional[PlanState]:
    if store is None or not account_fp:
        return None
    plan = store.tracked_plan(account_fp)
    if plan is None or not plan.get("version_row"):
        return None
    sessions = plan_sessions(plan["version_row"].get("body"))
    rows = {r["workout_key"]: r for r in store.links(plan["plan_id"])}
    return PlanState(plan, sessions, rows)


def _state(store: Optional[ps.PlanStore], account_fp: Optional[str], state: Any) -> Optional[PlanState]:
    """The state handed over (None: no plan), else read now."""
    if state is _READ:
        return _plan_state(store, account_fp)
    return state if isinstance(state, PlanState) else None


def _feedback_rows(store: Optional[ps.PlanStore], state: PlanState) -> List[Dict[str, Any]]:
    """The plan's feedback rows, read from the store on the first call for this state and kept on it."""
    if state.feedback is None:
        if store is None:  # a state handed over without its store: the reader answers as for a failed read
            raise ps.StoreError("plans: no plan store")
        state.feedback = list(store.feedback(state.plan["plan_id"]))
    return state.feedback


def main_session(sessions: Sequence[Mapping[str, Any]]) -> Optional[Mapping[str, Any]]:
    """The one session a day's `plan` shows (v4): the hard or long one, else the run, else the first (sessions
    in plan_sessions' order). None for no session."""
    hard = [s for s in sessions if s.get("hard_or_long") or s.get("role") in FIRST_ROLES]
    runs = [s for s in sessions if s.get("sport", SPORT) == SPORT]
    for found in (hard, runs, list(sessions)):
        if found:
            return found[0]
    return None


def _session_view(s: Mapping[str, Any], rows: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
    return {
        "workout_key": s["key"],
        "role": s["role"],
        "sport": s.get("sport", SPORT),
        "planned_km": s["km"],
        "planned_min": int(s["minutes"]) if s["minutes"] is not None else None,
        "link_status": (rows.get(s["key"]) or {}).get("link_status"),
    }


# 1.2.2: a fitness plan's block that ends within this many days of the report's day is said (block_ends)
BLOCK_ENDS_DAYS = 7
BLOCK_ENDS_TEXT = (
    "The plan's block ends on {end}: plan_preview with its plan_id and the same arguments plans the next block."
)


def block_ends(body: Any, day: dt.date) -> Optional[str]:
    """The hint for an active fitness plan (its stored body: inputs.goal fitness, fitness.end_date) whose block's
    last day is `day` or within BLOCK_ENDS_DAYS days after it: BLOCK_ENDS_TEXT with the day. None for any other
    plan, a block that ends later or is over, and a body that does not say."""
    if not isinstance(body, Mapping):
        return None
    inputs, fitness = body.get("inputs"), body.get("fitness")
    if not isinstance(inputs, Mapping) or inputs.get("goal") != "fitness" or not isinstance(fitness, Mapping):
        return None
    try:
        end = dt.date.fromisoformat(str(fitness.get("end_date")))
    except ValueError:
        return None
    return BLOCK_ENDS_TEXT.format(end=end.isoformat()) if 0 <= (end - day).days <= BLOCK_ENDS_DAYS else None


def today_plan(
    store: Optional[ps.PlanStore], account_fp: Optional[str], day: dt.date, *, state: Any = _READ
) -> Optional[Dict[str, Any]]:
    """Today's session of the tracked plan: {workout_key, date, role, sport, planned_km, planned_min,
    link_status, feedback_due, feedback_for}. A day of the plan without a run gives role "rest" and None
    session fields. feedback_for is the key of yesterday's or today's done or partial session that has no
    feedback yet (feedback_due: there is one). On a day with more than one session (v4: a swim and a run, a
    brick's ride and run) the session fields are main_session()'s and `plans` lists every session of the day
    ({workout_key, role, sport, planned_km, planned_min, link_status}, by key); a day with one session or none
    has no `plans`. A fitness plan whose block ends within BLOCK_ENDS_DAYS days adds block_ends (block_ends()).
    None without a plan, outside its weeks, or on a failure.
    state: refresh_links()'s answer (None: no plan), else the plan is read here."""
    try:
        got = _state(store, account_fp, state)
        if got is None:
            return None
        plan, sessions, rows = got.plan, got.sessions, got.rows
        body = plan["version_row"].get("body") or {}
        weeks = [w for w in body.get("weeks") or [] if isinstance(w, dict)]
        starts = [str(w.get("start")) for w in weeks]
        ends = [str(w.get("end")) for w in weeks]
        if not weeks or not min(starts) <= day.isoformat() <= max(ends):
            return None
        given = {r["workout_key"] for r in _feedback_rows(store, got)}
        due = [
            s["key"]
            for s in sessions
            if day - dt.timedelta(days=1) <= s["date"] <= day
            and (rows.get(s["key"]) or {}).get("link_status") in DONE + PARTIAL
            and s["key"] not in given
        ]
        todays = [s for s in sessions if s["date"] == day]
        today = main_session(todays)
        out: Dict[str, Any] = {
            "workout_key": None,
            "date": day.isoformat(),
            "role": "rest",
            "sport": None,
            "planned_km": None,
            "planned_min": None,
            "link_status": None,
        }
        if today is not None:
            out.update(_session_view(today, rows))
        out["feedback_due"] = bool(due)
        out["feedback_for"] = due[-1] if due else None
        if len(todays) > 1:  # v4: only on a day with more than one session, so run plans keep their answers
            out["plans"] = [_session_view(s, rows) for s in todays]
        hint = block_ends(body, day)
        if hint is not None:  # 1.2.2: only then, so every other plan keeps its answer
            out["block_ends"] = hint
        return out
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: today's plan session could not be read", exc)
        return None


def day_sessions(
    store: Optional[ps.PlanStore], account_fp: Optional[str], day: dt.date, *, state: Any = _READ
) -> List[Dict[str, Any]]:
    """Every session of the tracked plan on `day` for get_daily_status' recommendation (1.2.0 app test 9a):
    {workout_key, role, sport, hard_or_long, link_status, garmin_workout_id} (garmin_workout_id None while the
    session has no Garmin workout: plan writes off, or not committed). [] without a plan or on a failure.
    state: refresh_links()'s answer (None: no plan), else the plan is read here."""
    try:
        got = _state(store, account_fp, state)
        if got is None:
            return []
        return [
            {
                "workout_key": s["key"],
                "role": s["role"],
                "sport": s.get("sport", SPORT),
                "hard_or_long": bool(s.get("hard_or_long")),
                "link_status": (got.rows.get(s["key"]) or {}).get("link_status"),
                "garmin_workout_id": _int_id((got.rows.get(s["key"]) or {}).get("garmin_workout_id")),
            }
            for s in got.sessions
            if s["date"] == day and s["role"] not in UNTRACKED_ROLES
        ]
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: the day's plan sessions could not be read", exc)
        return []


def ours_by_garmin_id(
    store: Optional[ps.PlanStore], account_fp: Optional[str], workout_ids: Iterable[Any], *, state: Any = _READ
) -> Dict[int, Dict[str, Any]]:
    """Garmin workout id -> {workout_key, role} for the tracked plan's current workouts among workout_ids
    (a retired `key~hash` row, a replaced day's old workout, is not the plan's any more)."""
    try:
        wanted = {i for i in (_int_id(w) for w in workout_ids or []) if i is not None}
        got = _state(store, account_fp, state) if wanted else None
        if got is None:
            return {}
        return {
            int(r["garmin_workout_id"]): {"workout_key": r["workout_key"], "role": r["role"]}
            for r in got.rows.values()
            if r.get("garmin_workout_id") in wanted and "~" not in str(r.get("workout_key"))
        }
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: the plan's Garmin workouts could not be read", exc)
        return {}


def _done_on(session: Mapping[str, Any], rows: Mapping[str, Mapping[str, Any]]) -> dt.date:
    """The day a session was done: its planned date, a day earlier or later when its link says so."""
    status = str((rows.get(session["key"]) or {}).get("link_status") or "")
    shift = -1 if status.endswith("_early") else 1 if status.endswith("_late") else 0
    planned: dt.date = session["date"]
    return planned + dt.timedelta(days=shift)


def _hard_or_long(session: Mapping[str, Any]) -> bool:
    return bool(session.get("hard_or_long")) or session.get("role") in FIRST_ROLES


def _hard_left(got: PlanState, day: dt.date) -> bool:
    """True when a session of `day` that is hard or long (main_session's test) is not done or partly done yet."""
    return any(
        t["date"] == day
        and _hard_or_long(t)
        and (got.rows.get(t["key"]) or {}).get("link_status") not in DONE + PARTIAL
        for t in got.sessions
    )


def recent_pain(
    store: Optional[ps.PlanStore], account_fp: Optional[str], day: dt.date, *, state: Any = _READ
) -> Optional[Dict[str, Any]]:
    """The plan feedback behind get_daily_status' pain cap (daily status rules v3 and v4): of the plan's sessions
    planned or done (a day early or late, by its link) on `day` or the day before, the one whose feedback has pain
    of PAIN_CAP or more or sharp pain, the highest pain first (then sharp, then the latest date). {workout_key,
    date, role, sport, pain, pain_location, sharp, hard_left, created_at}: hard_left is True when a session of `day` that
    is hard or long (main_session's test) is not done or partly done yet. None without such feedback, without
    a plan, or on a failure. state: as for today_plan. recent_day_pain() reads the feedback by date."""
    try:
        got = _state(store, account_fp, state)
        if got is None:
            return None
        window = (day - dt.timedelta(days=1), day)
        by_key = {s["key"]: s for s in got.sessions}
        found = []
        for row in _feedback_rows(store, got):
            s = by_key.get(row.get("workout_key"))
            pain = sc.num(row.get("pain"))
            sharp = bool(row.get("sharp"))
            if s is None or not ((pain is not None and pain >= PAIN_CAP) or sharp):
                continue
            if s["date"] in window or _done_on(s, got.rows) in window:
                found.append((pain if pain is not None else -1, sharp, s["date"], s["key"], s, row))
        if not found:
            return None
        pain, sharp, _date, _key, s, row = max(found, key=lambda x: x[:4])
        return {
            "workout_key": s["key"],
            "date": s["date"].isoformat(),
            "role": s["role"],
            "sport": s.get("sport", SPORT),
            "pain": int(pain) if pain >= 0 else None,
            "pain_location": row.get("pain_location"),
            "sharp": sharp,
            "hard_left": _hard_left(got, day),
            "created_at": row.get("created_at"),  # when it was first logged; never in the answer
        }
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: the plan's feedback could not be read", exc)
        return None


def recent_day_pain(
    store: Optional[ps.PlanStore], account_fp: Optional[str], day: dt.date, *, state: Any = _READ
) -> Optional[Dict[str, Any]]:
    """The feedback by date behind get_daily_status' pain cap (daily status rules v4, 1.2.5): of the records
    log_feedback stored by date for `day` or the day before, the one with pain of PAIN_CAP or more or sharp pain,
    the highest pain first (then sharp, then the later date), as recent_pain() picks among plan sessions.
    {date, pain, pain_location, sharp, hard_left}: hard_left as recent_pain's, from the active plan's sessions of
    `day` (False without a plan). It needs no plan. None without such a record, without a store or an account,
    or on a failure. state: as for today_plan (None: no plan)."""
    if store is None or not account_fp:
        return None
    try:
        first = day - dt.timedelta(days=1)
        found = []
        for row in store.day_feedback(account_fp, first, day):
            when = row.get("day")
            pain = sc.num(row.get("pain"))
            sharp = bool(row.get("sharp"))
            if not isinstance(when, dt.date) or not first <= when <= day:
                continue
            if (pain is not None and pain >= PAIN_CAP) or sharp:
                found.append((pain if pain is not None else -1, sharp, when, row))
        if not found:
            return None
        pain, sharp, when, row = max(found, key=lambda x: x[:3])
        got = _state(store, account_fp, state)
        return {
            "date": when.isoformat(),
            "pain": int(pain) if pain >= 0 else None,
            "pain_location": row.get("pain_location"),
            "sharp": sharp,
            "hard_left": _hard_left(got, day) if got is not None else False,
        }
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: the feedback by date could not be read", exc)
        return None


def sharp_pain_days(
    store: Optional[ps.PlanStore], account_fp: Optional[str], first: dt.date, last: dt.date, *, state: Any = _READ
) -> List[dt.date]:
    """The dates from `first` to `last` log_feedback's sharp pain is for, oldest first (1.4.6, for get_daily_status'
    symptom_note): of a session of the active plan the day it was done, and the records by date, which need no plan.
    [] without one, without a store or an account, or on a failure. state: as for today_plan (None: no plan)."""
    if store is None or not account_fp:
        return []
    try:
        days = {r["day"] for r in store.day_feedback(account_fp, first, last) if r.get("sharp")}
        got = _state(store, account_fp, state)
        if got is not None:
            by_key = {s["key"]: s for s in got.sessions}
            keys = [r.get("workout_key") for r in _feedback_rows(store, got) if r.get("sharp")]
            days |= {_done_on(by_key[k], got.rows) for k in keys if k in by_key}
        return sorted(d for d in days if first <= d <= last)
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: the days with sharp pain could not be read", exc)
        return []


def feedback_by_date_summary(rows: Iterable[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """The week's feedback by date as numbers: days (records), rpe_max, pain_days (pain above 0), pain_max,
    pain_4_or_sharp_days (pain PAIN_CAP or more, or sharp) and by_day ({date, rpe, pain, pain_location, sharp}
    by date; the location is from the fixed list). None without a record."""
    by_day = [
        {
            "date": r["day"].isoformat(),
            "rpe": int(r["rpe"]) if sc.num(r.get("rpe")) is not None else None,
            "pain": int(r.get("pain") or 0),
            "pain_location": str(r.get("pain_location") or "none"),
            "sharp": bool(r.get("sharp")),
        }
        for r in sorted(rows, key=lambda r: r["day"])
        if isinstance(r.get("day"), dt.date)
    ]
    if not by_day:
        return None
    rpes = [d["rpe"] for d in by_day if d["rpe"] is not None]
    return {
        "days": len(by_day),
        "rpe_max": max(rpes) if rpes else None,
        "pain_days": sum(d["pain"] > 0 for d in by_day),
        "pain_max": max(d["pain"] for d in by_day),
        "pain_4_or_sharp_days": sum(d["pain"] >= PAIN_CAP or d["sharp"] for d in by_day),
        "by_day": by_day,
    }


def week_feedback_by_date(
    store: Optional[ps.PlanStore], account_fp: Optional[str], week_start: dt.date
) -> Optional[Dict[str, Any]]:
    """feedback_by_date_summary() of the account's feedback by date in the 7 days from week_start (1.2.5).
    It needs no plan. None without a record, without a store or an account, or on a failure."""
    if store is None or not account_fp:
        return None
    try:
        rows = store.day_feedback(account_fp, week_start, week_start + dt.timedelta(days=6))
        return feedback_by_date_summary(rows)
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: the feedback by date could not be read", exc)
        return None


def _race_days(body: Mapping[str, Any], day: dt.date) -> List[Dict[str, Any]]:
    """The plan's A race and B races on `day` or later: {race: A or B, date, kind (B only), days_to}."""
    out: List[Dict[str, Any]] = []
    race = body.get("race")
    entries = [("A", race)] if isinstance(race, Mapping) else []
    entries += [("B", b) for b in body.get("b_races") or [] if isinstance(b, Mapping)]
    for label, entry in entries:
        try:
            date = dt.date.fromisoformat(str(entry.get("date")))
        except ValueError:
            continue
        if date >= day:
            item: Dict[str, Any] = {"race": label, "date": date.isoformat(), "days_to": (date - day).days}
            if label == "B" and isinstance(entry.get("kind"), str):
                item["kind"] = entry["kind"]
            out.append(item)
    return sorted(out, key=lambda r: (r["date"], r["race"]))


def _last_pain(store: Optional[ps.PlanStore], got: PlanState, day: dt.date) -> Optional[Dict[str, Any]]:
    """The latest feedback up to `day` with pain above 0 or sharp pain: {date (the day the session was done),
    workout_key, pain, sharp, progression_hold (pain of PAIN_CAP or more, or sharp: log_feedback's test)}."""
    by_key = {s["key"]: s for s in got.sessions}
    found = []
    for row in _feedback_rows(store, got):
        s = by_key.get(row.get("workout_key"))
        pain = sc.num(row.get("pain"))
        sharp = bool(row.get("sharp"))
        if s is None or not ((pain is not None and pain > 0) or sharp):
            continue
        done = _done_on(s, got.rows)
        if done <= day:
            found.append((done, s["key"], pain, sharp))
    if not found:
        return None
    done, key, pain, sharp = max(found, key=lambda x: (x[0], x[1]))
    return {
        "date": done.isoformat(),
        "workout_key": key,
        "pain": int(pain) if pain is not None else None,
        "sharp": sharp,
        "progression_hold": sharp or (pain is not None and pain >= PAIN_CAP),
    }


def plan_context(
    store: Optional[ps.PlanStore], account_fp: Optional[str], day: dt.date, *, state: Any = _READ
) -> Optional[Dict[str, Any]]:
    """1.2.4: where `day` sits in the tracked plan, for get_daily_status' plan_context (facts the stored plan
    and its feedback hold; no rule): {week, weeks (the plan's last week number), phase, week_kind, races
    (_race_days), block_end and days_to_block_end (a fitness plan), last_pain (_last_pain)}. None without a
    plan, outside its weeks, or on a failure. state: as for today_plan."""
    try:
        got = _state(store, account_fp, state)
        if got is None:
            return None
        body = got.plan["version_row"].get("body") or {}
        weeks = [w for w in body.get("weeks") or [] if isinstance(w, dict)]
        current = next((w for w in weeks if str(w.get("start")) <= day.isoformat() <= str(w.get("end"))), None)
        if current is None:
            return None
        numbers = [w["week"] for w in weeks if isinstance(w.get("week"), int) and not isinstance(w.get("week"), bool)]
        out: Dict[str, Any] = {
            "week": current.get("week"),
            "weeks": max(numbers) if numbers else None,
            "phase": current.get("phase"),
            "week_kind": current.get("kind"),
            "races": _race_days(body, day),
        }
        fitness = body.get("fitness")
        if isinstance(fitness, Mapping):
            try:
                end = dt.date.fromisoformat(str(fitness.get("end_date")))
            except ValueError:
                pass
            else:
                out["block_end"], out["days_to_block_end"] = end.isoformat(), (end - day).days
        out["last_pain"] = _last_pain(store, got, day)
        return out
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: the plan context could not be read", exc)
        return None


def _counts(statuses: List[Any]) -> Dict[str, Any]:
    return {
        "planned": len(statuses),
        "done": sum(st in DONE for st in statuses),
        "partial": sum(st in PARTIAL for st in statuses),
        "replaced": statuses.count("replaced"),
        "missed": statuses.count("missed"),
        "open": statuses.count(None),
        "moved": sum(st in MOVED for st in statuses),
    }


def _sport_order(sport: str) -> Tuple[int, str]:
    """Swim, bike, run (the race's order), then any other (a triathlon race) by name."""
    order = ("swim", "bike", "run")
    return (order.index(sport), "") if sport in order else (len(order), sport)


def week_counts(
    store: Optional[ps.PlanStore], account_fp: Optional[str], week_start: dt.date, *, state: Any = _READ
) -> Optional[Dict[str, Any]]:
    """The tracked plan's sessions in the 7 days from week_start by stored link: planned, done, partial,
    replaced, missed, open (not settled yet) and moved (done or partial a day early or late). A multisport
    plan (v4: its sessions are of more than one sport) adds by_sport: the same counts per sport with sessions
    that week (swim, bike, run, then a triathlon race as "tri"). A fitness plan whose block ends in that week
    or within BLOCK_ENDS_DAYS days after it adds block_ends (block_ends()). None without a plan, without
    sessions that week, or on a failure. state: as for today_plan."""
    try:
        got = _state(store, account_fp, state)
        if got is None:
            return None
        sessions, rows = got.sessions, got.rows
        end = week_start + dt.timedelta(days=6)
        week = [s for s in sessions if week_start <= s["date"] <= end]
        if not week:
            return None
        out = _counts([(rows.get(s["key"]) or {}).get("link_status") for s in week])
        sports = sorted({s.get("sport", SPORT) for s in sessions}, key=_sport_order)
        if len(sports) > 1:  # v4: a multisport plan only, so single-sport plans keep their answers
            out["by_sport"] = {
                sport: _counts(
                    [(rows.get(s["key"]) or {}).get("link_status") for s in week if s.get("sport", SPORT) == sport]
                )
                for sport in sports
                if any(s.get("sport", SPORT) == sport for s in week)
            }
        hint = block_ends((got.plan.get("version_row") or {}).get("body"), week_start) or block_ends(
            (got.plan.get("version_row") or {}).get("body"), end
        )
        if hint is not None:
            out["block_ends"] = hint
        return out
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: the plan's week could not be read", exc)
        return None


def _zone_or_utc() -> dt.tzinfo:
    """REPORT_TZ (the server refuses to start without it); UTC where it is unset (a test)."""
    try:
        return sc.zone()
    except ValueError:
        return dt.timezone.utc


def _as_of(value: Any, tz: dt.tzinfo) -> Optional[str]:
    if not isinstance(value, dt.datetime):
        return None
    local = value.astimezone(tz) if value.tzinfo is not None else value
    return local.strftime("%Y-%m-%dT%H:%M")


def stored_links(store: ps.PlanStore, plan_id: str, tz: Optional[dt.tzinfo] = None) -> Dict[str, Any]:
    """plan_get's view: {links: [{key, date, status, as_of}], feedback: [{key, rpe, pain, pain_location,
    sharp}]}, each list only when it has rows. Raises plan_store errors."""
    out: Dict[str, Any] = {}
    rows = [r for r in store.links(plan_id) if r.get("link_checked_at") is not None]
    zone = (tz or _zone_or_utc()) if rows else dt.timezone.utc
    links = [
        {
            "key": r["workout_key"],
            "date": r["date_local"].isoformat() if isinstance(r["date_local"], dt.date) else str(r["date_local"]),
            "status": r["link_status"],
            "as_of": _as_of(r.get("link_checked_at"), zone),
        }
        for r in rows
    ]
    if links:
        out["links"] = links
    feedback = [
        {
            "key": r["workout_key"],
            "rpe": r["rpe"],
            "pain": r["pain"],
            "pain_location": r["pain_location"],
            "sharp": bool(r["sharp"]),
        }
        for r in store.feedback(plan_id)
    ]
    if feedback:
        out["feedback"] = feedback
    return out
