"""Plan writes: WriteService, the three tools' bodies, and the status helpers."""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import threading
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

import daily_status as ds
import plan_review as pr
import plan_store as ps
import red_flag_days as rfd
import status_common as sc
import tool_errors
import wire

from plan_writes.base import (
    BadInput,
    log,
    NOTE_DECLINED,
    NOTE_DONE,
    NOTE_DONE_FAILED_DELETES,
    NOTE_PARTIAL,
    NOTE_RED_FLAG_COMMIT,
    NOTE_REFUSED,
    NOTE_REFUSED_CREATES,
    NOTE_UNKNOWN,
    ReadFailed,
    REFUSED_REASONS,
    RETRY_AFTER_NETWORK_S,
    RETRY_AFTER_RATE_S,
    RETRY_AFTER_UNKNOWN_S,
    WHY_WAITING,
)
from plan_writes.ops import _hard_dates, cancel_ops, issued_on, op_summary, skip_reason, writes_today
from plan_writes.executor import Executor


# --- the tools -----------------------------------------------------------------------------------------------

# "by this call": a token an earlier call left partial already has workouts on Garmin (review 1.4.1 C7).
TEXT_DB = (
    "No data: the plan database did not answer; nothing was written to Garmin by this call. Try again in a few minutes."
)


def _answer(status: str, plan_id: Optional[str], **fields: Any) -> Dict[str, Any]:
    return {"status": status, "plan_id": plan_id, **fields}


def refused(plan_id: Optional[str], reason: str, **fields: Any) -> Dict[str, Any]:
    return _answer("refused", plan_id, reason=reason, note=REFUSED_REASONS.get(reason, NOTE_REFUSED), **fields)


def _replay(row: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """A done token's stored answer, marked replayed (no Garmin call), else None."""
    result = row.get("result")
    return {**result, "replayed": True} if row.get("status") == "done" and isinstance(result, dict) else None


def _parse_plan_id(value: Any) -> str:
    text = str(value or "").strip()
    if not ps.PLAN_ID_RE.fullmatch(text):
        raise BadInput("plan_id is 32 hex characters, as plan_preview returned it")
    return text


def _parse_token(value: Any, action: str, *, optional: bool = False) -> Optional[str]:
    text = str(value or "").strip()
    if optional and not text:
        return None
    try:
        return ps.check_token(text, action)
    except ValueError:
        name, source = {"commit": ("commit_token", "plan_preview"), "apply": ("apply_token", "plan_review_week")}.get(
            action, ("cancel_token", "plan_cancel")
        )
        raise BadInput(f"{name} must be the token {source} returned") from None


def _summary_for_confirm(action: str, ops: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """plan_confirm.confirm's arguments: a commit's creates (count, dates, roles) and its deletes of workouts this
    server added earlier (removes, remove_dates, remove_roles); a cancel's deletes (count, dates, roles)."""
    adds = [o for o in ops if o["op"] == "create"] if action in ("commit", "apply") else list(ops)
    drops = [o for o in ops if o["op"] != "create"] if action in ("commit", "apply") else []
    out: Dict[str, Any] = {
        "count": len(adds),
        "dates": sorted({str(o["date"]) for o in adds}),
        "roles": sorted(str(o["role"]) for o in adds),
    }
    if drops:
        out.update(
            removes=len(drops),
            remove_dates=sorted({str(o["date"]) for o in drops}),
            remove_roles=sorted(str(o["role"]) for o in drops),
        )
    return out


def _binding(*parts: Any) -> str:
    """What the confirmation binds its input-required round to (plan_confirm): a digest of the action, plan_id,
    token and change ids, so the token itself never goes into the round's state."""
    return hashlib.sha256(repr([str(p) for p in parts]).encode()).hexdigest()[:32]


def _is_input_required(value: Any) -> bool:
    """The input-required round's InputRequiredResult (mcp_types; this module does not import mcp)."""
    return not isinstance(value, str) and getattr(value, "result_type", None) == "input_required"


class WriteService:
    """plan_commit and plan_cancel, with the Garmin client, the store, the clock, the scope check and the
    confirmation passed in (tests use fakes)."""

    def __init__(
        self,
        get_client: Callable[[], Any],
        store: Callable[[], ps.PlanStore],
        today: Callable[[], dt.date],
        *,
        may_write: Callable[[], bool],
        confirm: Optional[Callable[..., Any]],
        executor_options: Optional[Dict[str, Any]] = None,
    ) -> None:
        self._client = get_client
        self._store = store
        self._today = today
        self._may_write = may_write
        self._confirm = confirm
        self._options = dict(executor_options or {})
        self._locks: Dict[str, threading.Lock] = {}
        self._locks_lock = threading.Lock()

    def _lock(self, plan_id: str) -> threading.Lock:
        with self._locks_lock:
            return self._locks.setdefault(plan_id, threading.Lock())

    async def _confirmed(self, ctx: Any, action: str, ops: Sequence[Mapping[str, Any]], bind: str) -> Any:
        """accepted, declined or unsupported (no elicitation: the token alone), or the input-required round's
        InputRequiredResult (protocol 2026-07-28: round 1 asks, nothing is written; the tool returns it as is).
        `bind` (_binding()) ties round 2's answer to this action, plan, token and change ids."""
        if self._confirm is None:
            return "unsupported"
        try:
            answer = await self._confirm(ctx, action=action, bind=bind, **_summary_for_confirm(action, ops))
        except Exception as exc:  # noqa: BLE001 - a failed confirmation never writes
            log.info("plans: the write confirmation failed (%s)", type(exc).__name__)
            return "declined"
        if _is_input_required(answer):
            return answer
        return answer if answer in ("accepted", "declined", "unsupported") else "declined"

    def _load(self, plan_id: str, token: str, action: str) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
        """(the plan, the token row). The plan is looked up among the history account's plans (as plan_get does);
        Executor.prepare then checks that Garmin answers for that account before any write."""
        store = self._store()
        row = store.token_row(token, plan_id, action)
        fp = store.history_account()
        return (store.get_plan(fp, plan_id) if fp is not None else None), row

    async def commit(self, plan_id: Any = "", commit_token: Any = "", ctx: Any = None) -> Any:
        return await self._run_token("commit", plan_id, commit_token, ctx)

    async def cancel(self, plan_id: Any = "", cancel_token: Any = "", ctx: Any = None) -> Any:
        try:
            pid = _parse_plan_id(plan_id)
            token = _parse_token(cancel_token, "cancel", optional=True)
        except BadInput as exc:
            return tool_errors.bad_input_text(str(exc))
        if not self._may_write():
            return sc.compact_json(refused(pid, "no_write_permission"))
        if token is None:
            return sc.compact_json(await asyncio.to_thread(self._cancel_preview, pid))
        return await self._run_token("cancel", pid, token, ctx)

    async def apply(self, plan_id: Any = "", apply_token: Any = "", change_ids: Any = "", ctx: Any = None) -> Any:
        """plan_apply_changes: the apply token of plan_review_week, for exactly the change ids it lists."""
        try:
            pid = _parse_plan_id(plan_id)
            token = _parse_token(apply_token, "apply")
            ids = parse_change_ids(change_ids)
        except BadInput as exc:
            return tool_errors.bad_input_text(str(exc))
        assert token is not None
        if not self._may_write():
            return sc.compact_json(refused(pid, "no_write_permission"))
        try:
            plan, row = await asyncio.to_thread(self._load, pid, token, "apply")
        except ps.TokenRefused as exc:
            return sc.compact_json(refused(pid, "expired" if exc.reason == "expired" else "unknown_token"))
        except (ps.StoreError, ValueError) as exc:
            log.warning("plans: plan_apply_changes could not read the store (%s)", type(exc).__name__)
            return TEXT_DB
        payload = row["ops"] if isinstance(row.get("ops"), dict) else {}
        if sorted(ids) != sorted(payload.get("change_ids") or []):
            return sc.compact_json(refused(pid, "changes_mismatch"))
        replay = _replay(row)
        if replay is not None:
            return sc.compact_json(replay)
        if plan is None or plan["status"] not in ps.OPEN_STATUSES:
            return sc.compact_json(refused(pid, "unknown_plan"))
        current = plan.get("version_row") or {}
        # Still the version the review read, or already the version this token stored (a resumed token).
        if int(row["version"]) != int(plan["current_version"]) and current.get("content_hash") != payload.get(
            "content_hash"
        ):
            return sc.compact_json(refused(pid, "superseded"))
        # Every change still stored as proposed or approved (a later review of the week removed or replaced it).
        try:
            stored = await asyncio.to_thread(self._store().changes_of, pid, ids)
            flagged = await asyncio.to_thread(
                self._red_flag, "apply", pid, str(plan["account_fp"]), payload, self._today()
            )
        except (ps.StoreError, ValueError) as exc:
            log.warning("plans: plan_apply_changes could not read the changes (%s)", type(exc).__name__)
            return TEXT_DB
        if {r["change_id"] for r in stored if r["status"] in ("proposed", "approved")} != set(ids):
            return sc.compact_json(refused(pid, "superseded"))
        if _status_changed("apply", plan, row):
            return sc.compact_json(refused(pid, "plan_changed"))
        if flagged is not None:
            return sc.compact_json(flagged)
        return await self._confirm_and_execute(
            ctx, "apply", pid, plan, row, token, payload, _binding("apply", pid, token, sorted(ids))
        )

    def _red_flag(
        self, action: str, pid: str, fp: str, payload: Mapping[str, Any], today: dt.date
    ) -> Optional[Dict[str, Any]]:
        """The refusal of a commit or an apply token that would write or change today's session on a day a red flag was
        logged (1.4.6): an easy session in place of a hard one is no rest. None when it writes later days only, when no
        flag holds, and for a cancel, which only deletes. Marks that cannot be read are a StoreError: nothing is
        written then."""
        store = self._store()
        if action == "apply":
            changes = store.changes_of(pid, list(payload.get("change_ids") or []))
            touched = any(pr.for_day((r.get("to_value") or {}).get("edits") or [], today) for r in changes)
        else:
            ops = [o for o in _runnable(payload.get("ops") or [], today, payload, action) if o["op"] == "create"]
            rows = {str(r["workout_key"]): r for r in store.write_rows(pid)} if ops else {}
            touched = any(writes_today(o, rows.get(str(o["key"])), today) for o in ops)
        if not touched:
            return None
        kinds = rfd.holds_for(store, fp, today, log)
        if kinds is None:
            raise ps.StoreError("the red-flag marks could not be read")
        if not kinds:
            return None
        out = refused(pid, "red_flag", red_flag_note=ds.RED_FLAG_DAY_EN[kinds])
        note = out.pop("note")  # after red_flag_note
        return {**out, "note": NOTE_RED_FLAG_COMMIT if action == "commit" else note}

    def _cancel_preview(self, pid: str) -> Dict[str, Any]:
        try:
            store = self._store()
            fp = store.history_account()
            plan = store.get_plan(fp, pid) if fp is not None else None
            if plan is None or plan["status"] not in ps.OPEN_STATUSES:
                return refused(pid, "unknown_plan")
            ops, kept = cancel_ops(store.write_rows(pid), self._today())
            ops["plan_status"] = plan["status"]
            token, expires = store.issue_token(pid, int(plan["current_version"] or 1), "cancel", ops)
        except (ps.StoreError, ValueError, ps.PlanNotFound) as exc:
            log.warning("plans: plan_cancel could not prepare (%s)", type(exc).__name__)
            return {"status": "refused", "plan_id": pid, "reason": "database", "note": TEXT_DB}
        return _answer(
            "preview",
            pid,
            cancel={"token": token, "expires_at": expires.isoformat(timespec="seconds"), "ops": op_summary(ops["ops"])},
            kept=kept,
            note=(
                "Nothing was deleted yet. Show the user what would be deleted; only after they approve, "
                "call plan_cancel again with this cancel_token. The plan is then cancelled."
            ),
        )

    async def _run_token(self, action: str, plan_id: Any, token_text: Any, ctx: Any) -> Any:
        try:
            pid = _parse_plan_id(plan_id)
            token = _parse_token(token_text, action)
        except BadInput as exc:
            return tool_errors.bad_input_text(str(exc))
        assert token is not None
        if not self._may_write():
            return sc.compact_json(refused(pid, "no_write_permission"))
        try:
            plan, row = await asyncio.to_thread(self._load, pid, token, action)
        except ps.TokenRefused as exc:
            return sc.compact_json(refused(pid, "expired" if exc.reason == "expired" else "unknown_token"))
        except (ps.StoreError, ValueError) as exc:
            log.warning("plans: plan_%s could not read the store (%s)", action, type(exc).__name__)
            return TEXT_DB
        replay = _replay(row)
        if replay is not None:
            return sc.compact_json(replay)
        if plan is None or plan["status"] not in ps.OPEN_STATUSES:
            return sc.compact_json(refused(pid, "unknown_plan"))
        if int(row["version"]) != int(plan["current_version"]) and not _proposal(action, plan, row):
            return sc.compact_json(refused(pid, "superseded"))
        if _status_changed(action, plan, row):
            return sc.compact_json(refused(pid, "plan_changed"))
        try:
            fp = str(plan["account_fp"])
            flagged = await asyncio.to_thread(self._red_flag, action, pid, fp, row["ops"], self._today())
        except (ps.StoreError, ValueError) as exc:
            log.warning("plans: plan_%s could not check today's red flag (%s)", action, type(exc).__name__)
            return TEXT_DB
        if flagged is not None:
            return sc.compact_json(flagged)
        return await self._confirm_and_execute(
            ctx, action, pid, plan, row, token, row["ops"], _binding(action, pid, token)
        )

    async def _confirm_and_execute(
        self,
        ctx: Any,
        action: str,
        pid: str,
        plan: Dict[str, Any],
        row: Dict[str, Any],
        token: str,
        payload: Mapping[str, Any],
        binding: str,
    ) -> Any:
        """The tail every token gate shares (commit, cancel and apply, after their own refusals): the user's
        confirmation for a token not used yet (the one of its first use for a resumed token), then the writes
        under the plan's lock in a worker thread (1.4.1 review R5: written twice before)."""
        today = self._today()
        ops = list(payload.get("ops") or [])
        shown = _runnable(ops, today, payload, action)
        stored_result = row.get("result")
        previous: Mapping[str, Any] = stored_result if isinstance(stored_result, dict) else {}
        if row["status"] == "issued":
            answer = await self._confirmed(ctx, action, shown, binding)
            if _is_input_required(answer):
                return answer
            if answer == "declined":
                return sc.compact_json(
                    _answer("declined", pid, confirmed_by=None, written=[], remaining=len(shown), note=NOTE_DECLINED)
                )
            confirmed_by = "elicitation" if answer == "accepted" else "token"
        else:
            confirmed_by = str(previous.get("confirmed_by") or "token")
        result = await asyncio.to_thread(self._execute_locked, action, plan, row, token, ops, today, confirmed_by)
        return sc.compact_json(result)

    def _execute_locked(
        self,
        action: str,
        plan: Dict[str, Any],
        row: Dict[str, Any],
        token: str,
        ops: List[Dict[str, Any]],
        today: dt.date,
        confirmed_by: str,
    ) -> Dict[str, Any]:
        """_execute under the plan's lock, taken and released by the worker thread itself: a cancelled tool call
        (notifications/cancelled, a client timeout) stops awaiting, but the thread keeps the lock until its
        writes end, so a second call for the plan answers busy instead of writing the same days again."""
        pid = str(plan["plan_id"])
        lock = self._lock(pid)
        if not lock.acquire(blocking=False):
            return refused(pid, "busy")
        try:
            # The token and the plan were read before the user's confirmation: read both again under the lock.
            # Replay the token when another call finished it meanwhile, refuse it when its first-use window
            # closed meanwhile, and write nothing when the plan changed meanwhile (plan_activate started or
            # stopped it, or a preview stored a new version).
            try:
                store = self._store()
                current = store.token_row(token, pid, action)
                fp = store.history_account()
                fresh = store.get_plan(fp, pid) if fp is not None else None
                flagged = None
                if fp is not None:  # logged while the form was open
                    flagged = self._red_flag(action, pid, fp, row["ops"], max(today, self._today()))
            except ps.TokenRefused as exc:
                return refused(pid, "expired" if exc.reason == "expired" else "unknown_token")
            except (ps.StoreError, ValueError) as exc:
                log.warning(
                    "plans: plan_%s could not read the token and the plan again (%s)", action, type(exc).__name__
                )
                return {"status": "refused", "plan_id": pid, "reason": "database", "note": TEXT_DB}
            replay = _replay(current)
            if replay is not None:
                return replay
            if (
                fresh is None
                or fresh.get("status") != plan.get("status")
                or int(fresh.get("current_version") or 0) != int(plan.get("current_version") or 0)
                or int(fresh.get("latest_version") or 0) != int(plan.get("latest_version") or 0)
            ):
                return refused(pid, "plan_changed")
            if flagged is not None:
                return flagged
            if _proposal(action, fresh, row):
                # the user confirmed this token: the proposed version it was issued for becomes the current one
                try:
                    store.adopt_version(pid, int(row["version"]))
                    fresh = store.get_plan(fp, pid) if fp is not None else None
                except (ps.StoreError, ValueError, ps.PlanNotFound) as exc:
                    log.warning("plans: plan_%s could not adopt the version (%s)", action, type(exc).__name__)
                    return {"status": "refused", "plan_id": pid, "reason": "database", "note": TEXT_DB}
                if fresh is None or int(fresh.get("current_version") or 0) != int(row["version"]):
                    return refused(pid, "plan_changed")
            # Midnight may have passed during the confirmation: every op is checked against the day it runs. A
            # later day only skips more ops (skip_reason), never writes more.
            today = max(today, self._today())
            return self._execute(action, fresh, row, token, ops, today, confirmed_by)
        finally:
            lock.release()

    def _execute(
        self,
        action: str,
        plan: Dict[str, Any],
        row: Dict[str, Any],
        token: str,
        ops: List[Dict[str, Any]],
        today: dt.date,
        confirmed_by: str,
    ) -> Dict[str, Any]:
        """The executor's work in a worker thread; catches everything and answers in JSON."""
        pid = str(plan["plan_id"])
        store = self._store()
        claimed = False
        ex: Optional[Executor] = None
        try:
            ex = Executor(self._client(), store, plan, today, **self._options)
            ex.action = action
            ex.issued_on = issued_on(row["ops"])
            ex.prepare([o["date"] for o in ops])
            ex.reconcile()
            if action == "cancel" and _cancel_grew(ex.rows.values(), today, row["ops"]):
                return refused(pid, "superseded")
            if action in ("commit", "apply") and _calendar_changed(ops, ex.entries, ex.our_ids, row["ops"]):
                return refused(pid, "calendar_changed")
            if action == "commit" and plan["status"] != "active":
                store.move_plan(pid, "active", today=today)  # an active plan whose race passed is finished
            version = int(row["version"])
            if action == "apply":
                # The new plan version the token carries (stored once: the same content again stores nothing),
                # then its workouts; the changes are approved now and applied once every write is done.
                version = _apply_version(store, plan, row["ops"])
                store.set_change_status(pid, list(row["ops"].get("change_ids") or []), "approved")
            if not store.claim_token(token):
                # finished meanwhile by a call this process's lock does not cover: its stored answer
                return _replay(store.token_row(token, pid, action)) or refused(pid, "busy")
            claimed = True
            ex.run(ops, version)
            status = ex.status()
            result = self._result(action, pid, ex, status, confirmed_by)
            if action == "apply":
                result.update(version=version, change_ids=list(row["ops"].get("change_ids") or []))
                if status == "done":
                    store.set_change_status(pid, result["change_ids"], "applied")
            if action == "cancel" and status == "done":
                store.move_plan(pid, "cancelled")
            store.finish_token(token, "done" if status == "done" else "partial", result)
            return result
        except ReadFailed as exc:
            out = refused(pid, exc.reason)
            if exc.group == tool_errors.RATE_LIMITED:
                out["retry_after_s"] = RETRY_AFTER_RATE_S
            return out
        except ps.PlanConflict:
            return refused(pid, "another_plan_active")
        except ps.PlanNotFound:
            return refused(pid, "unknown_plan")
        except ps.TokenRefused as exc:
            return refused(pid, "expired" if exc.reason == "expired" else "unknown_token")
        except Exception as exc:  # noqa: BLE001 - never raise from a write: say what may have happened
            if isinstance(exc, ps.StoreError) and not claimed:
                # 1.4.1 review C24: the store failed before the token was claimed, so this call wrote nothing to Garmin
                log.warning("plans: plan_%s could not use the store (%s)", action, type(exc).__name__)
                return {"status": "refused", "plan_id": pid, "reason": "database", "note": TEXT_DB}
            log.error("plans: plan_%s stopped (%s)", action, type(exc).__name__)
            result = _answer(
                "unknown",
                pid,
                confirmed_by=confirmed_by,
                note=NOTE_UNKNOWN.format(minutes=RETRY_AFTER_UNKNOWN_S // 60),
                retry_after_s=RETRY_AFTER_UNKNOWN_S,
            )
            if ex is not None:
                result.update(written=ex.out["written"], deleted=ex.out["deleted"])
            if claimed:
                try:
                    store.finish_token(token, "partial", result)
                except Exception as stored:  # noqa: BLE001 - the answer still goes out
                    # The token stays `running` until it is sent again (a resume within 24 hours settles it).
                    log.warning(
                        "plans: plan_%s: the token's partial answer was not stored (%s)", action, type(stored).__name__
                    )
            return result

    def _result(self, action: str, pid: str, ex: Executor, status: str, confirmed_by: str) -> Dict[str, Any]:
        out = ex.out
        if action in ("commit", "apply"):
            result = _answer(
                status,
                pid,
                confirmed_by=confirmed_by,
                written=out["written"],
                replaced=out["replaced"],
                conflicts=out["conflicts"],
                remaining=ex.remaining,
            )
            if out["kept"]:
                result["kept"] = out["kept"]
        else:
            result = _answer(
                status, pid, confirmed_by=confirmed_by, deleted=out["deleted"], kept=out["kept"], remaining=ex.remaining
            )
        if out["failed"]:
            result["failed"] = out["failed"]
        if status == "done" and out["failed"]:
            result["note"] = NOTE_DONE_FAILED_DELETES
        elif status == "done":
            result["note"] = NOTE_DONE + (" The plan is cancelled." if action == "cancel" else "")
        elif status == "unknown":
            result["retry_after_s"] = RETRY_AFTER_UNKNOWN_S
            result["note"] = NOTE_UNKNOWN.format(minutes=RETRY_AFTER_UNKNOWN_S // 60)
        elif ex.waiting and ex.stop is None:
            result["retry_after_s"] = RETRY_AFTER_UNKNOWN_S
            result["note"] = NOTE_PARTIAL.format(why=WHY_WAITING, when=f" in {RETRY_AFTER_UNKNOWN_S // 60} minutes")
        elif ex.stop == "rate_limited":
            result["retry_after_s"] = RETRY_AFTER_RATE_S
            result["note"] = NOTE_PARTIAL.format(why="Garmin's rate limit", when=" in 15 minutes or later")
        elif action != "cancel" and ex.refused_create and ex.stop is None and not ex.remaining:
            result["retry_after_s"] = None
            result["note"] = NOTE_REFUSED_CREATES
        elif action == "cancel" and out["failed"] and ex.stop is None and not ex.remaining:
            result["retry_after_s"] = None
            result["note"] = (
                "Garmin refused deleting the workouts in failed[]: they stay on Garmin and the plan stays "
                "open. The user can delete them in Garmin Connect."
            )
        elif ex.stop == "network":
            result["retry_after_s"] = RETRY_AFTER_NETWORK_S
            result["note"] = NOTE_PARTIAL.format(why="Garmin did not answer a write", when=" in a minute or two")
        else:
            result["retry_after_s"] = 0
            result["note"] = NOTE_PARTIAL.format(why="this call's write budget", when=" now")
        return result


def _runnable(
    ops: Sequence[Mapping[str, Any]], today: dt.date, payload: Mapping[str, Any], action: str
) -> List[Mapping[str, Any]]:
    """The ops the confirmation names: those skip_reason() lets run today (by their dates; the executor checks
    each op again, with its row, when it runs)."""
    when = issued_on(payload)
    return [o for o in ops if skip_reason([dt.date.fromisoformat(str(o["date"]))], today, when, action) is None]


def _status_changed(action: str, plan: Mapping[str, Any], row: Mapping[str, Any]) -> bool:
    """True when the plan's status changed since the token was issued (the payload's plan_status): a token
    issued while the plan was active never runs after plan_activate stop made it a draft again (it would start
    the plan the user stopped). A commit token issued on a draft may run on the plan started since (a commit
    starts it; another commit or plan_activate start did that already), but once it ran (its first run started
    the plan) it needs the plan active. A payload without plan_status (issued before this check) counts as
    issued on the status a commit's first run leaves: active for a token that ran, unchecked otherwise."""
    ops = row.get("ops")
    payload: Mapping[str, Any] = ops if isinstance(ops, dict) else {}
    expected = payload.get("plan_status")
    status = plan.get("status")
    if action == "commit":
        if row.get("status") != "issued" or expected == "active":
            return status != "active"
        return expected is not None and status not in ("draft", "active")
    return expected is not None and status != expected


def _cancel_grew(rows: Iterable[Mapping[str, Any]], today: dt.date, payload: Mapping[str, Any]) -> bool:
    """True when the plan has a workout to delete that the cancel token did not list (a commit after the cancel
    preview): the user approved deleting the listed ones only, and the plan must not end cancelled with workouts
    left on Garmin."""
    listed = {(str(o["key"]), o.get("workout_id")) for o in payload.get("ops") or []}
    # A row the token listed while its upload was unknown (no workout id yet) is the same row once reconciled.
    pending = {str(o["key"]) for o in payload.get("ops") or [] if o.get("workout_id") is None}
    now, _kept = cancel_ops(list(rows), today)
    return any((str(o["key"]), o.get("workout_id")) not in listed and str(o["key"]) not in pending for o in now["ops"])


def _calendar_changed(
    ops: Sequence[Mapping[str, Any]],
    entries: Sequence[Mapping[str, Any]],
    our_ids: Set[int],
    payload: Mapping[str, Any],
) -> bool:
    """True when a hard or long session that is not ours appeared next to (or on) a planned hard-or-long day
    since the preview."""
    hard_ops = {o["date"] for o in ops if o["op"] == "create" and o.get("hard_or_long")}
    if not hard_ops:
        return False
    new = set(_hard_dates(entries, our_ids, payload.get("lt_speed_mps"))) - set(payload.get("fixed_hard") or [])
    for day in new:
        try:
            d = dt.date.fromisoformat(day)
        except ValueError:
            continue
        near = {(d + dt.timedelta(days=k)).isoformat() for k in (-1, 0, 1)}
        if near & hard_ops:
            return True
    return False


def _proposal(action: str, plan: Mapping[str, Any], row: Mapping[str, Any]) -> bool:
    """A commit token issued for the active plan's proposed version (a plan_preview of the active plan, stored
    without moving current_version): the newest stored version, newer than the current one. Running the token
    adopts it."""
    version = int(row["version"])
    return (
        action == "commit"
        and plan.get("status") == "active"
        and version > int(plan.get("current_version") or 0)
        and version == int(plan.get("latest_version") or 0)
    )


def _apply_version(store: ps.PlanStore, plan: Mapping[str, Any], payload: Mapping[str, Any]) -> int:
    """Store the plan version an apply token carries; its number (the current one when it is stored already)."""
    _pid, version, _changed = store.save_preview(
        str(plan["account_fp"]),
        str(plan["plan_id"]),
        dt.date.fromisoformat(str(payload["race_date"])),
        int(payload["rules_version"]),
        dict(payload["inputs"]),
        dict(payload["body"]),
        str(payload["content_hash"]),
    )
    return int(version)


MAX_CHANGE_IDS = wire.MAX_CHANGE_IDS


def parse_change_ids(value: Any) -> List[str]:
    """Change ids (c + 16 hex) from a comma-separated text or a list; at least one, at most MAX_CHANGE_IDS."""
    items = value if isinstance(value, list) else str(value or "").replace(";", ",").split(",")
    ids = [str(v).strip() for v in items if str(v).strip()]
    if not ids or len(ids) > MAX_CHANGE_IDS or not all(ps.CHANGE_ID_RE.fullmatch(i) for i in ids):
        raise BadInput(
            f"change_ids must be 1 to {MAX_CHANGE_IDS} change ids from plan_review_week, separated by commas"
        )
    return sorted(set(ids))
