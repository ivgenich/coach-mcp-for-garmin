"""Answer helpers: the inputs shown, the window, the final-day check, carried edits, store error texts."""

from __future__ import annotations

import datetime as dt
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import plan_dto
import plan_engine as pe
import plan_sports as sp
import plan_store as ps
import status_common as sc

from plan_tools.texts import log, no_account_text, TEXT_DB, TEXT_STARTING, WINDOW_DAYS


# --- answers ---------------------------------------------------------------------------------------------------

# the inputs only a plan with runs uses (shown_inputs)
RUN_ONLY_INPUTS = ("run_days", "long_run_day", "quality_per_week", "max_long_km", "long_share", "easy_band_slowdown")


def shown_inputs(echo: Any) -> Any:
    """The answered inputs: the stored echo (hashed into content_hash, parsed back for a rebuild) without the run
    inputs when the plan has no runs. Live test A17: a swim or bike plan answered run_days, long_run_day,
    quality_per_week, max_long_km and long_share, which it never uses. The stored version keeps them."""
    if not isinstance(echo, Mapping):
        return echo
    sport = str(echo.get("sport") or "run")
    given = echo.get("plan_sports")
    sports = (
        [str(x) for x in given]
        if isinstance(given, list) and given
        else (["swim", "bike", "run"] if sport == "tri" else [sport])
    )
    if "run" in sports:
        return dict(echo)
    return {k: v for k, v in echo.items() if k not in RUN_ONLY_INPUTS}


def _slim(plan: Mapping[str, Any]) -> Dict[str, Any]:
    """The plan answer without each session's step list (its "structure" text says the same) and without the
    stored plan_basis (what a rebuild grows from); its inputs as shown_inputs gives them."""
    out = {k: v for k, v in plan.items() if k != "basis"}
    if "inputs" in out:
        out["inputs"] = shown_inputs(out["inputs"])
    out["weeks"] = [
        {**w, "sessions": [{k: v for k, v in s.items() if k != "steps"} for s in w["sessions"]]}
        for w in plan.get("weeks") or []
    ]
    return out


def window(plan: Mapping[str, Any], today: dt.date) -> List[Dict[str, Any]]:
    """The next WINDOW_DAYS days' runs as Garmin would show them: rendered from their workout JSON."""
    last = today + dt.timedelta(days=WINDOW_DAYS - 1)
    out = []
    for s, dto in plan_dto.session_dtos(plan):
        day = dt.date.fromisoformat(s["date"])
        if today <= day <= last:
            out.append({"date": s["date"], "key": s["key"], "workout": plan_dto.render(dto)})
    return out


def calendar_window(snap: pe.Snapshot, today: dt.date) -> List[Dict[str, Any]]:
    """The calendar's own sessions of the next 2 x WINDOW_DAYS days (1.2.0 app test): the plan works around them
    and its load cap counts them, but its weeks list only its own sessions, so a week the calendar fills looked
    gutted with no reason shown. Date, sport, minutes and km (null: unknown), hard, long, and hard_basis: "steps"
    when the workout's steps decided hard (as get_daily_status judges it), "name" when only its name and estimate
    could (no steps, or the details not read); never a workout name."""
    last = today + dt.timedelta(days=2 * WINDOW_DAYS - 1)
    return [
        {
            "date": f.date.isoformat(),
            "sport": f.sport,
            "minutes": int(round(f.minutes)) if f.minutes is not None else None,
            "km": round(f.km, 1) if f.km is not None else None,
            "hard": f.hard,
            "long": f.long,
            "hard_basis": f.basis or "name",
        }
        for f in sorted(snap.fixed, key=lambda f: (f.date, f.sport))
        if not f.own and today <= f.date <= last
    ]


def with_dto_checks(answer: Dict[str, Any], lt_speed: Optional[float], ftp_w: Optional[int] = None) -> Dict[str, Any]:
    checks = plan_dto.check_plan(answer, lt_speed, ftp_w)
    inv = dict(answer.get("invariants") or {})
    inv["checked"] = list(inv.get("checked") or []) + [c["id"] for c in checks]
    inv["failed"] = list(inv.get("failed") or []) + [c for c in checks if not c["ok"]]
    inv["ok"] = bool(inv.get("ok", True)) and all(c["ok"] for c in checks)
    inv["skipped"] = [c["id"] for c in checks if str(c.get("detail", "")).startswith("skipped")]
    answer["invariants"] = inv
    return answer


def plan_born(body: Any) -> Optional[dt.date]:
    """The day a stored plan counts as first built, for its week grid (plan_engine.build_plan(born=...)): the
    Sunday before its week 1, or week 1's Monday itself when the plan was built that Monday (no week 0 and no
    session on that Monday: a plan built on a Monday plans from the Tuesday). None without a week 1. The day
    stored with the version (plan_basis "born") wins: a plan built on a Sunday whose Monday has no session (a
    blocked date) is not one built on that Monday."""
    basis = body.get("basis") if isinstance(body, dict) else None
    if isinstance(basis, dict) and isinstance(basis.get("born"), str):
        try:
            return dt.date.fromisoformat(basis["born"])
        except ValueError:
            pass
    weeks = [w for w in (body.get("weeks") if isinstance(body, dict) else None) or [] if isinstance(w, dict)]
    try:
        first = next(dt.date.fromisoformat(str(w["start"])) for w in weeks if w.get("week") == 1)
    except (StopIteration, KeyError, ValueError):
        return None
    early = any(w.get("week") == 0 for w in weeks) or any(
        s.get("date") == first.isoformat() for s in _all_sessions(body)
    )
    return first - dt.timedelta(days=1) if early else first


def build_rebuilt(inputs: pe.PlanInputs, snap: pe.Snapshot, prior: Any, *, what_if_runs: bool = True) -> Dict[str, Any]:
    """build_plan for plan_preview: a stored plan (`prior`, its version body) rebuilt keeps its week grid and
    its history (build_plan(born=..., history=...): the weeks that ended by today and today's sessions up to
    today stay as stored, the rest is planned around them and the merged plan is checked whole), so tracking,
    log_feedback and plan_review_week still find the past weeks' sessions; None: a new plan. what_if_runs False:
    no what-if variants (plan_preview with edits, WHAT_IF_SKIPPED)."""
    if not isinstance(prior, dict):
        return pe.build_plan(inputs, snap, what_if_runs=what_if_runs)
    return pe.build_plan(inputs, snap, what_if_runs=what_if_runs, born=plan_born(prior), history=prior)


def check_final_days(answer: Dict[str, Any]) -> None:
    """one_run_per_day once more on a rebuilt version as it will be stored (its history included): a session key
    twice, a day with two runs (a run session: no sport or sport run, or the run of a brick, "-brick"; a B race
    when it is a run or a triathlon, plan_sports.b_race_sport) or a day with more than ps.MAX_SESSIONS_PER_DAY
    sessions fails the invariant, so the preview gets no commit token. A swim or ride beside the day's run is legal
    in a plan of several sports, a swim or bike B race too."""
    keys: Dict[str, int] = {}
    runs: Dict[str, int] = {}
    days: Dict[str, int] = {}
    for s in _all_sessions(answer):
        key, day = str(s.get("key")), str(s.get("date"))
        keys[key] = keys.get(key, 0) + 1
        days[day] = days.get(day, 0) + 1
        if s.get("role") == "b_race" or sp.key_slot(key) == "b":
            run = sp.b_race_sport(s) in ("run", "tri")
        else:
            run = s.get("sport") in (None, "run") or key.endswith("-brick")
        if run:
            runs[day] = runs.get(day, 0) + 1
    problems = (
        [f"{d}: {n} runs" for d, n in sorted(runs.items()) if n > 1]
        + [f"{d}: {n} sessions" for d, n in sorted(days.items()) if n > ps.MAX_SESSIONS_PER_DAY]
        + [f"key {k}: {n} sessions" for k, n in sorted(keys.items()) if n > 1]
    )
    if not problems:
        return
    inv = answer.setdefault("invariants", {})
    failed = [dict(i) for i in inv.get("failed") or [] if isinstance(i, dict)]
    old = next((i for i in failed if i.get("id") == "one_run_per_day"), None)
    detail = "; ".join(problems[:5])
    if old is None:
        failed.append({"id": "one_run_per_day", "ok": False, "detail": detail})
    else:
        old["detail"] = "; ".join(x for x in (old.get("detail"), detail) if x)
    inv.update(ok=False, failed=failed)


def local_day(stamp: Any) -> str:
    """A stored timestamp as the local date (REPORT_TZ, the zone "today" is in; UTC when it is not set)."""
    if not isinstance(stamp, dt.datetime):
        return str(stamp or "")[:10]
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.timezone.utc)
    try:
        zone: dt.tzinfo = sc.zone()
    except ValueError:
        zone = dt.timezone.utc
    day: str = stamp.astimezone(zone).date().isoformat()
    return day


def _all_sessions(body: Any) -> List[Dict[str, Any]]:
    weeks = body.get("weeks") if isinstance(body, dict) else None
    if not isinstance(weeks, list):
        return []
    return [s for w in weeks if isinstance(w, dict) for s in w.get("sessions") or [] if isinstance(s, dict)]


def _sources(failed: Sequence[str]) -> Dict[str, Any]:
    return {"sources_failed": list(failed)}


GOAL_CHECKS = ("goal_vs_threshold", "goal_vs_prediction", "goal_unrealistic")


def goal_feasibility(feas: Any, inputs: pe.PlanInputs) -> Any:
    """The feasibility as plan_assess and plan_preview answer it: corrected_goal (and corrected_goal_s) only when a
    goal was given and is out of reach (one of GOAL_CHECKS failed), else null (1.2, app test: a slower "corrected
    goal" came back with no goal given). The engine's value stays its own (the paces of a plan with no goal use
    it); content_hash does not cover the feasibility."""
    if not isinstance(feas, dict) or feas.get("corrected_goal_s") is None:
        return feas
    out_of_reach = any(c.get("id") in GOAL_CHECKS and not c.get("ok") for c in feas.get("checks") or ())
    if inputs.goal_time_s and out_of_reach:
        return feas
    return {**feas, "corrected_goal_s": None, "corrected_goal": None}


def honest_verdict(answer: Dict[str, Any]) -> Any:
    """plan_assess' feasibility, whose verdict is null with the reason in "why" when no plan can be built (the "plan: ..."
    entry of missing) and no check calls the goal unrealistic: plan_preview refuses the same arguments, so
    "feasible" would promise a plan there is none of (review of 1.4.5: an account without any training)."""
    feas = answer.get("feasibility")
    refused = next((m[6:] for m in answer.get("missing") or () if str(m).startswith("plan: ")), None)
    if refused is None or not isinstance(feas, dict) or feas.get("verdict") == "unrealistic":
        return feas
    return {**feas, "verdict": None, "why": f"no plan can be built, so plan_preview refuses too: {refused}"}


# live test A4/B11: a stored edit carried into a rebuild that no longer applies
CARRIED_REASON = "no longer fits the rebuilt plan"


def _edit_last_day(o: pe.Override) -> Optional[dt.date]:
    """The last day an edit names (its date, date_b, its key's date or its week's Sunday); None: none."""
    days = [d for d in (o.date, o.date_b) if d is not None]
    if o.week_start is not None:
        days.append(o.week_start + dt.timedelta(days=6))
    m = re.match(r"^(\d{8})-", o.key or "")
    if m:
        try:
            days.append(dt.datetime.strptime(m.group(1), "%Y%m%d").date())
        except ValueError:
            pass
    return max(days) if days else None


def stored_edits(prior: Any, today: dt.date) -> Tuple[pe.Override, ...]:
    """The applied edits of a stored version (its inputs' overrides) that still name a day after today: a
    rebuild keeps the days up to today as stored, so an edit of those days has nothing left to change."""
    import plan_review as pr

    echo = prior.get("inputs") if isinstance(prior, Mapping) else None
    if not isinstance(echo, Mapping):
        return ()
    try:
        edits = pr.overrides_from_echo(echo.get("overrides"))
    except (KeyError, ValueError, TypeError):
        return ()
    return tuple(o for o in edits if (_edit_last_day(o) or today + dt.timedelta(days=1)) > today)


def _carried_answer(
    answer: Dict[str, Any], carried: Sequence[Mapping[str, Any]], dropped: Sequence[Mapping[str, Any]]
) -> None:
    """Marks the refused edits that were carried from the stored version (carried, reason CARRIED_REASON), warns
    overrides_not_carried with their days, and answers the stored edits the call's overrides replaced
    (overrides.dropped)."""
    ov = answer.get("overrides")
    if not isinstance(ov, dict):
        return
    lost = []
    for r in ov.get("refused") or []:
        if isinstance(r, dict) and r.get("edit") in carried:
            r.update(carried=True, reason=CARRIED_REASON)
            lost.append(r)
    if lost:
        days = sorted(
            {str(r["edit"][k]) for r in lost for k in ("date", "date_b", "week_start") if r["edit"].get(k)}
            | {
                f"{str(r['edit']['key'])[:4]}-{str(r['edit']['key'])[4:6]}-{str(r['edit']['key'])[6:8]}"
                for r in lost
                if re.match(r"^\d{8}-", str(r["edit"].get("key") or ""))
            }
        )
        answer.setdefault("warnings", []).append(
            {
                "id": "overrides_not_carried",
                "dates": days,
                "detail": f"{len(lost)} of the {len(carried)} edits of the stored version "
                f"{CARRIED_REASON if len(lost) == 1 else CARRIED_REASON.replace('fits', 'fit', 1)} and "
                f"{'is' if len(lost) == 1 else 'are'} not in this version (overrides.refused, carried: "
                f"each with the rule it now breaks); the others are kept",
            }
        )
    if dropped:
        ov["dropped"] = [dict(o) for o in dropped]


def _without_overrides(echo: Mapping[str, Any]) -> Dict[str, Any]:
    """A plan's inputs echo without its overrides and the review's slower bands (no tool argument sets those):
    whether a call changes anything but its edits."""
    return {k: v for k, v in echo.items() if k not in ("overrides", "easy_band_slowdown")}


def _store_error_text(store: Optional[ps.PlanStore]) -> str:
    if store is None:  # the store could not even be built
        return TEXT_DB
    try:
        return TEXT_DB if store.ready() else TEXT_STARTING
    except Exception:  # noqa: BLE001 - the database is down: the generic text
        return TEXT_DB


def _not_owner(store: ps.PlanStore, profile: Optional[str], account_fp: str) -> Optional[str]:
    """None when Garmin account `profile` owns the plan stored under `account_fp`, else the text to answer. A
    store call (the fingerprint's salt): run it in a worker thread, never on the event loop (review 4 L1)."""
    if profile is None:
        return no_account_text(store)
    try:
        mine = store.account_fp(profile)
    except ps.StoreError as exc:
        log.warning("plans: the account could not be checked (%s)", exc.label())
        return _store_error_text(store)
    except ValueError:
        return no_account_text(store)
    return None if mine == account_fp else no_account_text(store)
