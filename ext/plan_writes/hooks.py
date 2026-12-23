"""Plan writes: the review hook (apply_section, plan_review_week) and the preview hook (commit_section)."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, Mapping, Optional, Sequence

import daily_status as ds
import plan_store as ps
import red_flag_days as rfd

from plan_writes.base import (
    BadInput,
    COMMIT_DAYS_DEFAULT,
    COMMIT_DAYS_MAX,
    log,
    NOTE_TODAY_LEFT_OUT,
    ON_GARMIN,
    WHY_ONLY_TODAY,
)
from plan_writes.ops import commit_ops, op_summary, without_today


# --- review hook (plan_review_week, Stage 4) ------------------------------------------------------------------


def apply_ops(
    plan: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    *,
    today: dt.date,
    tag: str,
    plan_id: str,
    fixed_hard: Sequence[str],
    lt_speed: Optional[float],
    keep_today: bool,
) -> Dict[str, Any]:
    """The ops of an apply token: the days this plan has on Garmin from today on (to its last one), written
    again from the new version as a commit would (create the changed workouts, then delete the old ones).
    Today's workout is left alone unless rule A8 (a red day, or a rest or no-hard cap) changed it: a new version
    never plans today."""
    on = [
        r
        for r in rows
        if r["state"] in ON_GARMIN + ("unknown", "uploading", "scheduling")
        and r.get("garmin_workout_id")
        and r["date_local"] >= today
        and "~" not in str(r["workout_key"])
    ]
    if not on:
        return {"kind": "apply", "days": 0, "ops": [], "fixed_hard": list(fixed_hard), "lt_speed_mps": lt_speed}
    days = (max(r["date_local"] for r in on) - today).days + 1
    base = commit_ops(
        plan, rows, today=today, days=days, tag=tag, plan_id=plan_id, fixed_hard=fixed_hard, lt_speed=lt_speed
    )
    ops = [o for o in base["ops"] if keep_today or o["date"] != today.isoformat()]
    return {
        "kind": "apply",
        "days": days,
        "ops": ops,
        "fixed_hard": list(fixed_hard),
        "lt_speed_mps": lt_speed,
        "issued_on": today.isoformat(),
    }


def apply_section(
    store: ps.PlanStore,
    plan: Mapping[str, Any],
    answer: Mapping[str, Any],
    snap: Any,
    accepted: Sequence[str],
    proposed: Sequence[Mapping[str, Any]],
    today: dt.date,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """plan_review_week's "apply" object: an apply token (at1.) bound to the plan, its current version, the
    accepted change ids, the new version (inputs, body, content hash) and the exact ops; or token null and why."""
    pid, version = str(plan["plan_id"]), int(plan["current_version"])
    if not accepted:
        return {"token": None, "why": "the plan rules refused every proposed change (refused)"}
    if not (answer.get("invariants") or {}).get("ok", False):
        return {"token": None, "why": "a plan rule check failed (invariants.failed): no token while any fails"}
    if profile in (None, "") or store.account_fp(profile) != plan["account_fp"]:
        return {"token": None, "why": "the plan belongs to another Garmin account"}
    rows = store.write_rows(pid)
    a8 = any(r["change_id"] in accepted and r["kind"] == "easy_today" for r in proposed)
    fixed = sorted({f.date.isoformat() for f in getattr(snap, "fixed", ()) if f.hard or f.long})
    lt = getattr(snap, "lt_speed_mps", None)
    ops = apply_ops(
        answer,
        rows,
        today=today,
        tag=store.install_tag(),
        plan_id=pid,
        fixed_hard=fixed,
        lt_speed=float(lt) if lt else None,
        keep_today=a8,
    )
    if not ops["days"]:
        return {
            "token": None,
            "change_ids": sorted(accepted),
            "why": (
                "the plan has no workouts on Garmin from today on: plan_preview with accept_changes builds "
                "the new version without writes"
            ),
        }
    body = {k: v for k, v in answer.items() if k not in ("window", "sources_failed")}
    payload = {
        **ops,
        "plan_status": plan.get("status"),
        "change_ids": sorted(accepted),
        "inputs": answer["inputs"],
        "body": body,
        "content_hash": answer["content_hash"],
        # 1.2.2: a fitness plan has no race; it runs to its last day
        "race_date": str((answer.get("race") or {}).get("date") or answer["fitness"]["end_date"]),
        "rules_version": int(answer["rules_version"]),
    }
    token, expires = store.issue_token(pid, version, "apply", payload)
    return {
        "token": token,
        "expires_at": expires.isoformat(timespec="seconds"),
        "change_ids": sorted(accepted),
        "dates": sorted({o["date"] for o in ops["ops"]}),
        "ops": op_summary(ops["ops"]),
    }


# --- preview hook --------------------------------------------------------------------------------------------


def parse_commit_days(value: Any) -> int:
    if value in (None, ""):
        return COMMIT_DAYS_DEFAULT
    try:
        days = int(value)
    except (TypeError, ValueError):
        raise BadInput(f"commit_days must be a whole number from 1 to {COMMIT_DAYS_MAX}") from None
    if isinstance(value, bool) or not 1 <= days <= COMMIT_DAYS_MAX:
        raise BadInput(f"commit_days must be a whole number from 1 to {COMMIT_DAYS_MAX}")
    return days


# Row states a write that has not finished leaves: a timed-out request (unknown), or a process stopped in the middle
# of one (uploading, scheduling: SIGKILL on a redeploy). Only a token run of the plan settles them (reconcile()).
UNSETTLED_STATES = ("unknown", "uploading", "scheduling")


def _nothing_to_write(rows: Sequence[Mapping[str, Any]], today: dt.date, days: int) -> str:
    """Why a preview has no commit token when commit_ops found nothing to write. A session of the window whose
    write never finished is not on Garmin for sure: the answer says so, and how it is settled, instead of saying
    every session is on Garmin (scan V1-L05). Counts and dates only, in the log too."""
    last = today + dt.timedelta(days=days - 1)
    unsettled = [
        r
        for r in rows
        if r["state"] in UNSETTLED_STATES and today <= r["date_local"] <= last and "~" not in str(r["workout_key"])
    ]
    if not unsettled:
        return "every session of the window is already on Garmin"
    log.warning(
        "plans: preview: %d session(s) of the window wait for an earlier commit to finish; no token", len(unsettled)
    )
    days_named = ", ".join(sorted({r["date_local"].isoformat() for r in unsettled}))
    many = "s" if len(unsettled) > 1 else ""
    return (
        f"an earlier plan_commit stopped before Garmin confirmed {len(unsettled)} session{many} of the window "
        f"({days_named}): nothing else is left to write. Send that commit's token again to settle "
        "them (it can be resumed for 24 hours after that commit started); otherwise any later plan_commit of "
        "this plan checks them first."
    )


def commit_section(
    store: ps.PlanStore,
    answer: Mapping[str, Any],
    snap: Any,
    saved: Mapping[str, Any],
    today: dt.date,
    days: int,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """The preview's "commit" object: a token and its ops, or token null and why. `profile` is the Garmin
    account the preview read (the plan was stored under its fingerprint)."""
    pid, version = saved.get("plan_id"), saved.get("version")
    if not pid or not version:
        return {"token": None, "why": "the preview was not stored"}
    if not (answer.get("invariants") or {}).get("ok", False):
        return {"token": None, "why": "a plan rule check failed (invariants.failed): no token while any fails"}
    crowded = ps.day_session_problems(answer)
    if crowded:  # v4: never stored either (save_preview); kept here so no token is issued for such a plan
        return {"token": None, "why": f"a day holds too many sessions ({crowded[0]})"}
    try:
        if profile in (None, ""):
            return {"token": None, "why": "Garmin did not give the account id this time"}
        plan = store.get_plan(store.account_fp(profile), pid)
        if plan is None or plan["status"] not in ps.OPEN_STATUSES:
            return {"token": None, "why": "the plan is not open"}
        rows = store.write_rows(pid)
        fixed = sorted({f.date.isoformat() for f in getattr(snap, "fixed", ()) if f.hard or f.long})
        lt = getattr(snap, "lt_speed_mps", None)
        ops = commit_ops(
            answer,
            rows,
            today=today,
            days=days,
            tag=store.install_tag(),
            plan_id=pid,
            fixed_hard=fixed,
            lt_speed=float(lt) if lt else None,
        )
        kept, flagged = without_today(ops["ops"], rows, today), {}
        if len(kept) != len(ops["ops"]):  # 1.4.6: a session of today; on a red-flag day the token leaves it out
            kinds = rfd.holds_for(store, str(plan["account_fp"]), today, log)
            if kinds is None:
                raise ps.StoreError("the red-flag marks could not be read")
            if kinds:
                ops["ops"] = kept
                flagged = {"red_flag_note": ds.RED_FLAG_DAY_EN[kinds], "note": NOTE_TODAY_LEFT_OUT}
        if not ops["ops"] and flagged:
            return {**flagged, "token": None, "why": WHY_ONLY_TODAY, "ops": []}
        if not ops["ops"]:
            return {"token": None, "why": _nothing_to_write(rows, today, days), "ops": []}
        ops["plan_status"] = plan["status"]
        token, expires = store.issue_token(pid, int(version), "commit", ops)
    except (ps.StoreError, ValueError, ps.PlanNotFound) as exc:
        log.warning("plans: no commit token (%s)", type(exc).__name__)
        return {"token": None, "why": "the plan database did not answer"}
    return {
        **flagged,
        "token": token,
        "expires_at": expires.isoformat(timespec="seconds"),
        "days": days,
        "dates": sorted({o["date"] for o in ops["ops"]}),
        "ops": op_summary(ops["ops"]),
    }
