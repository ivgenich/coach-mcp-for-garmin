"""PlanService: plan_assess, plan_preview, plan_get and log_feedback."""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import daily_status as ds
import plan_engine as pe
import plan_fitness
import plan_store as ps
import plan_tracking
import red_flag_days as rfd
import status_common as sc
import tool_errors

from plan_tools.texts import (
    ACTIVITY_PAIN_DETAIL, CLEAR_ONLY_DETAIL, HOLD_PAIN, log, no_account_text, NOTE, NOTE_ACCEPT, NOTE_CARRIED, NOTE_CARRIED_NO_CHANGE,
    NOTE_CONTINUED, NOTE_DAY, NOTE_DAY_CLEARED, NOTE_DAY_HELD, NOTE_DAY_NOTHING, NOTE_DAY_PAIN, NOTE_DAY_PLAN, NOTE_DAY_SHARP, NOTE_DRAFT,
    NOTE_EDITS_STAY, NOTE_FEEDBACK, NOTE_HELD, NOTE_HOLD, NOTE_HOLD_SHARP, NOTE_LINKS, NOTE_NEWER, NOTE_NO_CHANGE, NOTE_NO_OVERRIDE, NOTE_NOT_SAVED,
    NOTE_PROPOSED, NOTE_RED_FLAG_TODAY, NOTE_RULES, NOTE_STORED, TEXT_DB, TEXT_DRAFT, TEXT_GOAL_CHANGED, TEXT_NO_OPEN_SESSION,
    TEXT_NO_OPEN_SESSION_SHARP, TEXT_NO_PLAN, TEXT_NOT_FOUND,
    TEXT_STARTING, WHY_FITNESS_OVER,
)  # fmt: skip
from plan_tools.parse import (
    _commit_days, BadInput, parse_plan_id,
)  # fmt: skip
from plan_tools.inputs import (
    plan_inputs, stored_day,
)  # fmt: skip
from plan_tools.snapshot import (
    fetch_snapshot, own_workout_ids,
)  # fmt: skip
from plan_tools.answers import (
    _all_sessions, _carried_answer, _not_owner, _slim, _sources, _store_error_text, _without_overrides, build_rebuilt,
    calendar_window, check_final_days, goal_feasibility, honest_verdict, local_day, stored_edits, window, with_dto_checks,
)  # fmt: skip
from plan_tools.build_queue import (
    build_queue_full, Busy, off_loop, TEXT_BUSY, WHAT_IF_SKIPPED,
)  # fmt: skip
from plan_tools.feedback import (
    feedback_args, feedback_day, NO_SESSION_DETAIL, refused_feedback, values_or_flag,
)  # fmt: skip


def _zone() -> dt.tzinfo:
    """The report's zone; UTC when it is not set, since the record is stored and the answer must not fail for it."""
    try:
        return sc.zone()
    except ValueError:
        return dt.timezone.utc


# plan_preview(accept_changes)'s refusal of a change to today's session on a red-flag day (1.4.6)
REFUSED_RED_FLAG = {"rule": "red_flag", "value": "today's session", "limit": "no change on a day a red flag was logged"}


def _for_day(row: Mapping[str, Any], day: dt.date) -> bool:
    """Whether a stored change changes the session of `day` itself (plan_review.for_day)."""
    import plan_review as pr

    return pr.for_day((row.get("to_value") or {}).get("edits") or [], day)


def _iso_day(value: Any) -> Optional[dt.date]:
    """A stored session's date, or None when it has none that reads."""
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        return None


class PlanService:
    """The three tools' work, Garmin client and store passed in (tests use fakes)."""

    def __init__(
        self,
        get_client: Callable[[], Any],
        store: Callable[[], ps.PlanStore],
        today: Callable[[], dt.date],
    ) -> None:
        self._client = get_client
        self._store = store
        self._today = today

    async def assess(self, **args: Any) -> str:
        today = self._today()
        try:
            inputs = plan_inputs(today, **args)
        except BadInput as exc:
            return tool_errors.bad_input_text(str(exc))
        if build_queue_full():
            return TEXT_BUSY
        try:
            snap, _pid, failed = await fetch_snapshot(
                self._client(), today, inputs.race_date, own_ids=await self._own_ids(), sports=inputs.sports
            )
        except sc.SystemicFailure as exc:
            return f"Error: {exc}"
        try:
            answer = await off_loop(pe.assess, inputs, snap)
        except Busy:
            return TEXT_BUSY
        answer["feasibility"] = goal_feasibility(honest_verdict(answer), inputs)
        answer.update(_sources(failed))
        answer["note"] = NOTE
        return sc.compact_json(answer)

    async def _own_ids(self) -> Optional[Set[int]]:
        return await asyncio.to_thread(own_workout_ids, self._store)

    # PLAN_WRITES=on (plan_writes): set by register(); adds the "commit" object (a commit token) to a preview.
    commit_hook: Optional[Callable[..., Dict[str, Any]]] = None

    async def preview(self, plan_id: Any = "", commit_days: Any = None, accept_changes: Any = "", **args: Any) -> str:
        today = self._today()
        if str(accept_changes or "").strip():
            return await self._accept(plan_id, commit_days, accept_changes, today)
        try:
            inputs = plan_inputs(today, **args)
            pid = parse_plan_id(plan_id)
            days = _commit_days(commit_days) if self.commit_hook is not None else None
        except BadInput as exc:
            return tool_errors.bad_input_text(str(exc))
        if build_queue_full():
            return TEXT_BUSY
        try:
            snap, profile, failed = await fetch_snapshot(
                self._client(), today, inputs.race_date, inputs.course_id, await self._own_ids(), inputs.sports
            )
        except sc.SystemicFailure as exc:
            return f"Error: {exc}"
        prior, ended = (
            (await asyncio.to_thread(self._prior_state, pid, profile, today)) if pid is not None else (None, None)
        )
        if prior is not None and plan_fitness.is_fitness(prior) != (inputs.goal == plan_fitness.GOAL):
            return tool_errors.bad_input_text(TEXT_GOAL_CHANGED)  # 1.2.2: a stored plan keeps its goal
        # Live test A4/B11: a new version of a stored plan built from the call's inputs alone lost the edits the
        # stored version had applied. With no overrides argument they are carried into the rebuild (the ones
        # that no longer apply are refused with CARRIED_REASON); given overrides replace them (overrides.dropped).
        carried: List[Dict[str, Any]] = []
        dropped: List[Dict[str, Any]] = []
        stored = stored_edits(prior, today)
        if stored and not str(args.get("overrides") or "").strip():
            inputs = dataclasses.replace(inputs, overrides=stored)
            carried = [o.echo() for o in stored]
        elif stored:
            given = [o.echo() for o in inputs.overrides]
            dropped = [o.echo() for o in stored if o.echo() not in given]
        try:
            built, kept_inputs = await off_loop(self._built, inputs, snap, prior, pid, profile, carried, dropped)
        except pe.PlanError as exc:
            return tool_errors.bad_input_text(str(exc))
        except Busy:
            return TEXT_BUSY
        if kept_inputs is None:
            return sc.compact_json(built)
        answer, inputs = built, kept_inputs
        answer["window"] = window(answer, today)
        answer.update(_sources(failed))
        # a preview of an active plan is a proposal: the plan stays on the version the user agreed to
        saved = await asyncio.to_thread(self._save, answer, inputs, pid, profile, False, ended, today)
        answer["stored"] = saved
        if self.commit_hook is not None:
            answer["commit"] = await asyncio.to_thread(self._commit, answer, snap, saved, today, days, profile)
        answer = _slim(answer)
        answer["calendar"] = calendar_window(snap, today)  # answered, never stored
        answer["note"] = NOTE + (" " + NOTE_NOT_SAVED.format(why=saved["why"]) if saved.get("why") else "")
        if saved.get("proposed"):
            answer["note"] += " " + NOTE_PROPOSED.format(current=saved["current_version"], version=saved["version"])
        if saved.get("continued"):
            answer["note"] += " " + NOTE_CONTINUED.format(version=saved["version"])
        return sc.compact_json(answer)

    def _built(
        self,
        inputs: pe.PlanInputs,
        snap: pe.Snapshot,
        prior: Any,
        pid: Optional[str],
        profile: Optional[str],
        carried: List[Dict[str, Any]],
        dropped: List[Dict[str, Any]],
    ) -> Tuple[Dict[str, Any], Optional[pe.PlanInputs]]:
        """A preview's CPU work, run by off_loop (B-1): (the answer with its checks, the inputs the version keeps),
        or (the unchanged answer, None) when every edit was refused for a stored plan and nothing else changed.
        A plan with edits builds no what-if variants (WHAT_IF_SKIPPED). Raises pe.PlanError."""
        plan = build_rebuilt(inputs, snap, prior, what_if_runs=not inputs.overrides)
        refused = plan["overrides"]["refused"]
        if refused:
            # A refused edit is never stored: the version keeps only the edits that applied (its inputs and
            # content_hash), and with none applied to a stored plan no new version is made (not when a
            # carried edit is refused: the stored version holds it, the rebuilt plan cannot).
            kept = tuple(plan["_check"]["ctx"].applied_overrides)
            inputs = dataclasses.replace(inputs, overrides=kept)
            if pid is not None and not kept and not any(r.get("edit") in carried for r in refused):
                # only when the call changes nothing else: new B races, days or a goal in the same call
                # still make a new version (app test 6.3)
                same = self._unchanged(pid, profile, refused, inputs)
                if same is not None:
                    return same, None
            plan = build_rebuilt(inputs, snap, prior, what_if_runs=not inputs.overrides)
            plan["overrides"]["refused"] = refused + plan["overrides"]["refused"]
        answer = pe.plan_answer(plan)
        if inputs.overrides:
            answer["what_if"] = []
            answer["warnings"] = list(answer.get("warnings") or []) + [{**WHAT_IF_SKIPPED, "dates": []}]
        _carried_answer(answer, carried, dropped)
        answer["feasibility"] = goal_feasibility(answer.get("feasibility"), inputs)
        answer["basis"] = pe.plan_basis(plan)  # stored with the version for the next rebuild, never answered
        if prior is not None:
            check_final_days(answer)
        return with_dto_checks(answer, snap.lt_speed_mps, snap.ftp_w), inputs

    def _prior_state(
        self, pid: str, profile: Optional[str], today: Optional[dt.date]
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """(the stored body of plan `pid` of this account, None) for an open plan (None, None when the store
        did not answer; the save then says why). 1.2.2, a fitness plan's next block: a finished fitness plan
        whose block ended at most plan_fitness.CONTINUE_DAYS before `today` gives (its body, "continued"), so
        the preview goes on from it on its week grid and the save makes it a draft again; one that ended
        earlier gives (None, the text that says so): the preview is a new plan's and is not stored. A finished
        race plan, a cancelled plan and no plan give (None, None), as before."""
        if profile is None:
            return None, None
        try:
            store = self._store()
            row = store.get_plan(store.account_fp(profile), pid)
        except (ps.StoreError, ValueError) as exc:
            log.warning("plans: the stored plan could not be read (%s)", type(exc).__name__)
            return None, None
        if row is None or not row.get("version_row"):
            return None, None
        body = row["version_row"].get("body")
        if not isinstance(body, dict):
            return None, None
        if row.get("status") in ps.OPEN_STATUSES:
            return body, None
        end = row.get("race_date")
        if (
            row.get("status") != "finished"
            or today is None
            or not plan_fitness.is_fitness(body)
            or not isinstance(end, dt.date)
        ):
            return None, None
        if (today - end).days <= plan_fitness.CONTINUE_DAYS:
            return body, "continued"
        return None, WHY_FITNESS_OVER.format(days=plan_fitness.CONTINUE_DAYS, end=end.isoformat())

    async def _accept(self, plan_id: Any, commit_days: Any, accept_changes: Any, today: dt.date) -> str:
        """plan_preview(accept_changes=...): a new version of the stored plan with the approved changes."""
        import plan_review as pr
        import plan_review_tools as prt
        import plan_writes

        try:
            pid = parse_plan_id(plan_id)
            if pid is None:
                raise BadInput("accept_changes needs the plan_id of the reviewed plan")
            ids = plan_writes.parse_change_ids(accept_changes)
            days = _commit_days(commit_days) if self.commit_hook is not None else None
        except plan_writes.BadInput as exc:
            return tool_errors.bad_input_text(str(exc).replace("change_ids", "accept_changes"))
        except BadInput as exc:
            return tool_errors.bad_input_text(str(exc))
        if build_queue_full():
            return TEXT_BUSY
        rows = await asyncio.to_thread(self._accept_rows, pid, ids, today)
        if isinstance(rows, str):
            return rows
        store, row, found, links, prior, red_flag = rows
        try:
            inputs = pr.inputs_from_echo(row["version_row"]["inputs"])
        except (KeyError, ValueError, TypeError):
            return tool_errors.bad_input_text(
                "the stored plan's inputs are from an older release: call plan_preview with them"
            )
        unknown = [
            {"change_id": c, "rule": "unknown_change", "value": c, "limit": "a change_id from plan_review_week"}
            for c in ids
            if c not in {r["change_id"] for r in found}
        ]
        try:
            snap, profile, failed = await fetch_snapshot(
                self._client(),
                today,
                inputs.race_date,
                inputs.course_id,
                await asyncio.to_thread(own_workout_ids, lambda: store),
                inputs.sports,
            )
        except sc.SystemicFailure as exc:
            return f"Error: {exc}"
        other = await asyncio.to_thread(_not_owner, store, profile, row["account_fp"])
        if other is not None:
            return other
        stored = {
            **row["version_row"]["body"],
            "inputs": row["version_row"]["body"].get("inputs") or row["version_row"]["inputs"],
        }
        flagged: Dict[str, Any] = {}
        if red_flag:  # 1.4.6: no change to today's session on a red-flag day; the later days' go through
            flagged = {"red_flag_note": red_flag}
            unknown += [{"change_id": r["change_id"], **REFUSED_RED_FLAG} for r in found + prior if _for_day(r, today)]
            found, prior = ([r for r in some if not _for_day(r, today)] for some in (found, prior))
        open_ids = [r for r in found if r["status"] in ("proposed", "approved")]
        gone = [
            {"change_id": r["change_id"], "rule": "already_applied", "value": r["status"], "limit": None}
            for r in found
            if r not in open_ids
        ]
        # review 4 L2: the patch rebuilds the checks of every changed version (CPU, about 0.4 s for 6 changes), so
        # it takes the build lock like any build instead of running beside one
        try:
            answer, accepted, refused, applied = await off_loop(
                prt.patched,
                stored,
                [prt.change_for_apply(r) for r in prior + open_ids],
                today,
                pr.done_km(stored, links),
                snap.lt_speed_mps,
            )
        except Busy:
            return TEXT_BUSY
        prior_ids = {r["change_id"] for r in prior}
        carried = [c for c in applied if c in prior_ids]
        accepted = [c for c in accepted if c not in prior_ids]
        applied = [c for c in applied if c not in prior_ids]
        if not applied:  # the latest proposal already holds the earlier changes: nothing new to store
            # Advice only, or the plan already at or below every accepted change: no new version (and no token).
            return sc.compact_json(
                {
                    "kind": "plan_changes",
                    **flagged,
                    "plan_id": pid,
                    "version": row["current_version"],
                    "changes": {"accepted": accepted, "refused": refused + gone + unknown},
                    "stored": {"plan_id": pid, "version": row["current_version"], "changed": False},
                    "note": (NOTE_RED_FLAG_TODAY + " No new plan version was stored." if flagged else NOTE_NO_CHANGE)
                    + (" " + NOTE_CARRIED_NO_CHANGE.format(latest=row["latest_version"]) if prior else ""),
                }
            )
        answer["window"] = window(answer, today)
        answer.update(_sources(failed))
        new_inputs = pr.inputs_from_echo(answer["inputs"])
        # Security review B-2 (1.2.0): plan_preview is hinted read-only, so accepting stores a proposal like any
        # other preview of the active plan; only plan_activate start (or this answer's commit token) makes it
        # current, after the user agreed. Before, a client that runs read-only tools without asking let a steered
        # model switch the plan the server follows with plan_review_week's change ids alone.
        saved = await asyncio.to_thread(self._save, answer, new_inputs, pid, profile, False)
        answer["stored"] = saved
        if saved.get("version") and accepted:
            try:
                await asyncio.to_thread(store.set_change_status, pid, accepted, "approved")
            except (ps.StoreError, ValueError) as exc:
                log.warning("plans: the accepted changes were not marked (%s)", type(exc).__name__)
        answer["changes"] = {
            "accepted": accepted,
            "applied": applied,
            "refused": refused + gone + unknown,
            # every week each applied change altered (its own, and the later long sessions the
            # step rule held lower: review 1.2.4)
            "weeks": pr.applied_weeks(answer, applied),
        }
        if carried:
            answer["changes"]["carried"] = carried
        # 1.4.1 review C22: the token sat under `if carried:`, so the first accept with writes on had none and a
        # second accept with writes off failed on the hook's assert after storing its version
        if self.commit_hook is not None:
            answer["commit"] = await asyncio.to_thread(self._commit, answer, snap, saved, today, days, profile)
        answer = _slim(answer)
        # answered, never stored, as plan_preview's own (release review T6: the accepted version left it out)
        answer["calendar"] = calendar_window(snap, today)
        answer["note"] = (
            NOTE + " " + NOTE_ACCEPT + (" " + NOTE_NOT_SAVED.format(why=saved["why"]) if saved.get("why") else "")
        )
        if saved.get("proposed"):
            answer["note"] += " " + NOTE_PROPOSED.format(current=saved["current_version"], version=saved["version"])
        if carried:
            answer["note"] += " " + NOTE_CARRIED.format(ids=", ".join(carried))
        if flagged:
            answer["note"] = NOTE_RED_FLAG_TODAY + " " + answer["note"]
        return sc.compact_json({**flagged, **answer})  # red_flag_note first; an older stored plan has no "kind"

    def _accept_rows(
        self, pid: str, ids: Sequence[str], today: dt.date
    ) -> str | Tuple[Any, Dict[str, Any], List[Dict[str, Any]], Dict[str, Any], List[Dict[str, Any]], Optional[str]]:
        """accept_changes' store reads, run in a worker thread: (store, the plan's row, its rows of `ids`, the
        link status of each workout key, the changes approved earlier that the current version does not hold
        yet, red_flag_note when one of these changes today's session on a red-flag day), or the text to answer
        (no account recorded, no such open plan, a store that does not answer).
        Review 4 L1 (1.2.0): these ran on the server's event loop, and PgPlanStore opens a connection for each
        call, so every other request waited for four round trips (1.2 s with 0.3 s stand-ins)."""
        store = None
        try:
            store = self._store()
            fp = store.history_account()
            row = store.get_plan(fp, pid) if fp is not None else None
            if row is None or not row.get("version_row") or row.get("status") not in ps.OPEN_STATUSES:
                return TEXT_NOT_FOUND if fp is not None else no_account_text(store)
            found = store.changes_of(pid, list(ids))
            links = {str(r["workout_key"]): r.get("link_status") for r in store.links(pid)}
            # Verifier of final6 (F2): accepting stores a proposal (B-2) and the plan stays on its current version,
            # so a second accept before plan_activate patched the current version with the second batch only, and
            # the latest proposal lost the first batch although its changes stood "approved". While a later
            # proposal is pending, the changes approved earlier that the current version does not hold yet are
            # patched in first, so the latest proposal holds every accepted change.
            prior: List[Dict[str, Any]] = []
            if int(row.get("latest_version") or 0) > int(row["current_version"]):
                review = (row["version_row"].get("body") or {}).get("review")
                held = set(review.get("applied") or []) if isinstance(review, dict) else set()
                prior = [
                    r
                    for r in store.changes_of(pid)
                    if r["status"] == "approved" and r["change_id"] not in held and r["change_id"] not in ids
                ]
            red_flag = None
            if fp is not None and any(_for_day(r, today) for r in found + prior):
                kinds = rfd.holds_for(store, fp, today, log)
                if kinds is None:
                    raise ps.StoreError("the red-flag marks could not be read")
                red_flag = ds.RED_FLAG_DAY_EN[kinds] if kinds else None
        except (ps.StoreError, ValueError) as exc:
            log.warning("plans: plan_preview could not read the changes (%s)", type(exc).__name__)
            return _store_error_text(store) if store is not None else TEXT_DB
        return store, row, found, links, prior, red_flag

    def _commit(
        self,
        answer: Dict[str, Any],
        snap: pe.Snapshot,
        saved: Dict[str, Any],
        today: dt.date,
        days: Any,
        profile: Optional[str],
    ) -> Dict[str, Any]:
        assert self.commit_hook is not None
        try:
            return self.commit_hook(self._store(), answer, snap, saved, today, days, profile)
        except Exception as exc:  # noqa: BLE001 - the preview answers without a token
            log.warning("plans: no commit token (%s)", type(exc).__name__)
            return {"token": None, "why": "the plan database did not answer"}

    def _unchanged(
        self, pid: str, profile: Optional[str], refused: List[Dict[str, Any]], inputs: pe.PlanInputs
    ) -> Optional[Dict[str, Any]]:
        """Every override refused for a stored plan: its current version, unchanged (no new version), or None
        when that plan cannot be read (the preview then answers as usual and says why it was not stored), or
        when the call's other inputs (`inputs` without the refused edits) differ from the current version's:
        those still apply (1.2, app test 6.3: a new B race given with a refused edit was dropped)."""
        if profile is None:
            return None
        try:
            store = self._store()
            row = store.get_plan(store.account_fp(profile), pid)
        except (ps.StoreError, ValueError) as exc:
            log.warning("plans: the stored plan could not be read (%s)", type(exc).__name__)
            return None
        if row is None or not row.get("version_row") or row.get("status") not in ps.OPEN_STATUSES:
            return None
        stored = row["version_row"].get("inputs")
        if not isinstance(stored, dict) or _without_overrides(stored) != _without_overrides(inputs.echo()):
            return None
        version = row["current_version"]
        # app test 7a: overrides.dropped answered here too (empty: the current version, with its own edits, is
        # what stays), and the note says the stored edits stay
        kept = stored.get("overrides") or []
        return {
            "kind": "plan_overrides",
            "plan_id": pid,
            "version": version,
            "overrides": {"applied": [], "refused": refused, "dropped": []},
            "stored": {"plan_id": pid, "version": version, "changed": False},
            "note": NOTE_NO_OVERRIDE.format(
                stay=" " + NOTE_EDITS_STAY.format(n=len(kept), s="" if len(kept) == 1 else "s") if kept else ""
            ),
        }

    def _save(
        self,
        answer: Dict[str, Any],
        inputs: pe.PlanInputs,
        pid: Optional[str],
        profile: Optional[str],
        adopt: bool = True,
        ended: Optional[str] = None,
        today: Optional[dt.date] = None,
    ) -> Dict[str, Any]:
        """Store the answer as the plan's next version. adopt False: on an active plan the version is a proposal
        (stored.proposed, with the current_version the plan stays on). ended (_prior_state): "continued" stores
        a finished fitness plan's next block and makes the plan a draft again (stored.continued); any other
        text is why this plan_id cannot be continued, and nothing is stored."""
        if profile is None:
            return {
                "plan_id": None,
                "version": None,
                "changed": False,
                "why": "Garmin did not give the account id this time",
            }
        if ended is not None and ended != "continued":
            return {"plan_id": None, "version": None, "changed": False, "why": ended}
        since = today - dt.timedelta(days=plan_fitness.CONTINUE_DAYS) if ended == "continued" and today else None
        crowded = ps.day_session_problems(answer)  # v4: the store refuses such a body (check_day_sessions)
        if crowded:
            return {
                "plan_id": None,
                "version": None,
                "changed": False,
                "why": f"not stored: a day holds too many sessions ({crowded[0]})",
            }
        store = None
        try:
            store = self._store()
            fp = store.account_fp(profile)
            body = {k: v for k, v in answer.items() if k not in ("window", "sources_failed")}
            if isinstance(body.get("overrides"), dict):  # refused and dropped edits are answered, never stored
                body["overrides"] = {k: v for k, v in body["overrides"].items() if k != "dropped"}
                body["overrides"]["refused"] = []
            # the rules the body's weeks were built under: a preview's are the server's; an accepted review
            # change patches the stored body, whose weeks keep the rules it was stored under (1.2.2 review: the
            # patched body of a plan stored under rules 4 was stamped 5, so plan_get no longer said
            # rules_changed; plan_writes._apply_version keeps the body's own, as here)
            own = body.get("rules_version")
            rules_version = own if isinstance(own, int) and not isinstance(own, bool) and own >= 1 else pe.RULES_VERSION
            new_id, version, changed = store.save_preview(
                fp,
                pid,
                stored_day(inputs),
                rules_version,
                inputs.echo(),
                body,
                answer["content_hash"],
                adopt=adopt,
                reopen_since=since,
            )
            row = store.get_plan(fp, new_id) if not adopt else None
        except ps.PlanNotFound:
            return {
                "plan_id": None,
                "version": None,
                "changed": False,
                "why": "there is no open plan with this plan_id for this Garmin account",
            }
        except (ps.StoreError, ValueError) as exc:
            log.warning("plans: the preview could not be stored (%s)", type(exc).__name__)
            text = _store_error_text(store) if store is not None else TEXT_DB
            why = "the plan store is still starting" if text == TEXT_STARTING else "the plan database did not answer"
            return {"plan_id": None, "version": None, "changed": False, "why": why}
        out = {"plan_id": new_id, "version": version, "changed": changed}
        if row is not None and int(row.get("current_version") or 0) != int(version):
            out.update(proposed=True, current_version=int(row["current_version"]))
        if since is not None:
            out["continued"] = True
        return out

    def get(self, plan_id: Any = "") -> str:
        try:
            pid = parse_plan_id(plan_id)
        except BadInput as exc:
            return tool_errors.bad_input_text(str(exc))
        store = None
        try:
            store = self._store()
            fp = store.history_account()
            if fp is None:  # only the plans of the account the history index belongs to
                return no_account_text(store)
            row = store.get_plan(fp, pid)
        except ps.StoreError as exc:
            log.warning("plans: plan_get failed (%s)", type(exc).__name__)
            return _store_error_text(store) if store is not None else TEXT_DB
        if row is None or not row.get("version_row"):
            return TEXT_NOT_FOUND if pid else TEXT_NO_PLAN
        v = row["version_row"]
        created = v.get("created_at")
        day = local_day(created)
        answer = _slim(dict(v["body"]))
        answer["stored"] = {
            "plan_id": row["plan_id"],
            "version": v["version"],
            "status": row["status"],
            "built_on": day,
            "rules_version": v["rules_version"],
        }
        answer["note"] = NOTE + " " + NOTE_STORED.format(day=day)
        if v["rules_version"] != pe.RULES_VERSION:
            # 1.2 (app test 0.2): the server's rules beside the stored ones
            answer["stored"].update(rules_changed=True, server_rules_version=pe.RULES_VERSION)
            answer["note"] += " " + NOTE_RULES.format(stored=v["rules_version"], server=pe.RULES_VERSION)
        latest = int(row.get("latest_version") or v["version"])
        if row["status"] == "active" and latest > int(v["version"]):
            answer["stored"]["proposed_version"] = latest
            answer["note"] += " " + NOTE_NEWER.format(latest=latest, current=v["version"])
        if row["status"] == "draft":
            answer["note"] += " " + NOTE_DRAFT
        try:
            tracked = plan_tracking.stored_links(store, row["plan_id"])
        except (ps.StoreError, ValueError) as exc:
            log.warning("plans: plan_get could not read the links (%s)", type(exc).__name__)
            tracked = {}
        if tracked:
            # Stage 3: each tracked session's link "as of" its last refresh (get_daily_status), and feedback.
            answer["tracking"] = tracked
            answer["note"] += " " + NOTE_LINKS
        return sc.compact_json(answer)

    def feedback(
        self,
        workout_key: Any = "",
        rpe: Any = None,
        pain: Any = None,
        pain_location: Any = None,
        sharp: Any = None,
        plan_id: Any = "",
        date: Any = "",
        clear: Any = False,
    ) -> str:
        """log_feedback: store RPE and pain for one session of the active plan; a later call for the same session
        changes only the fields it gives (None: not given). A draft is refused. With date instead of workout_key
        (1.2.5): the same for any other session of that day (feedback_by_date)."""
        if not isinstance(clear, bool):
            return tool_errors.bad_input_text("clear must be true or false")
        if (date is not None and date != "") or clear:
            return self.feedback_by_date(workout_key, rpe, pain, pain_location, sharp, plan_id, date, clear)
        if not str(workout_key or "").strip():
            return tool_errors.bad_input_text(NO_SESSION_DETAIL)
        try:
            key, values = feedback_args(workout_key, rpe, pain, pain_location, sharp)
            pid = parse_plan_id(plan_id)
        except BadInput as exc:
            return tool_errors.bad_input_text(str(exc))
        store = None
        try:
            store = self._store()
            fp = store.history_account()
            if fp is None:  # like plan_get: only the plans of the account the history index belongs to
                return no_account_text(store)
            row = store.get_plan(fp, pid)  # no plan_id: the active plan, else the latest draft (refused below)
            if row is None and pid:
                return TEXT_NOT_FOUND
            if row is None or not row.get("version_row") or row.get("status") not in ps.OPEN_STATUSES:
                # nothing is stored, but sharp pain told now is a red flag all the same
                return TEXT_NO_OPEN_SESSION_SHARP if sharp is True else TEXT_NO_OPEN_SESSION
            if row["status"] == "draft":
                return TEXT_DRAFT
            session = next((s for s in _all_sessions(row["version_row"].get("body")) if s.get("key") == key), None)
            if session is None:
                return tool_errors.bad_input_text("workout_key is not a session of the plan; use a key from plan_get")
            if str(session.get("date") or "") > (self._today() + dt.timedelta(days=1)).isoformat():
                return tool_errors.bad_input_text(
                    "workout_key names a session after tomorrow; give feedback once it is done"
                )
            old = next((f for f in store.feedback(row["plan_id"]) if f.get("workout_key") == key), None)
            try:  # the record this call leaves, checked before the write (the store merges the same way)
                if isinstance(values, BadInput):
                    raise values
                merged = ps.merge_feedback(old, *values)
            except (BadInput, ps.FeedbackError) as exc:
                return refused_feedback(exc, store, fp, _iso_day(session.get("date")), self._today(), pain, sharp)
            created = store.save_feedback(row["plan_id"], key, *values)
        except ps.PlanNotFound:
            return TEXT_NOT_FOUND if pid else TEXT_NO_PLAN
        except (ps.StoreError, ValueError) as exc:
            log.warning("plans: log_feedback failed (%s)", type(exc).__name__)
            return _store_error_text(store) if store is not None else TEXT_DB
        rpe_v, pain_v, location, sharp_v = merged
        hold = pain_v >= HOLD_PAIN or sharp_v
        note = NOTE_HOLD if hold else NOTE_FEEDBACK
        day, today = _iso_day(session.get("date")), self._today()
        given, new = {"sharp": sharp}, {"sharp": sharp_v}
        # the session can be yesterday's or tomorrow's: its date does not say when the old record was logged
        old_today = old is not None and rfd.logged_today(old, today, _zone())
        held: Tuple[str, ...] = ()
        if day is not None:
            held = rfd.holds_after(store, fp, rfd.SOURCE_SESSION, day, today, given, old, new, old_today, log)
        if sharp is True and sharp_v and "symptoms" not in held:  # reported in this call
            note = NOTE_HOLD_SHARP
        elif held:  # logged before, today (1.4.5)
            note = NOTE_HELD[held]
        answer = {
            "stored": True,
            "updated": not created,
            "plan_id": row["plan_id"],
            "workout_key": key,
            "date": session.get("date"),
            "role": session.get("role"),
            "rpe": rpe_v,
            "pain": pain_v,
            "pain_location": location,
            "sharp": sharp_v,
            "progression_hold": hold,
            "note": note,
        }
        return sc.compact_json(answer)

    def refused_call(self, arguments: Dict[str, Any]) -> str:
        """log_feedback's answer to a call with sharp pain whose rpe, pain or place launch.py refused before the tool ran
        (tool_answers.REFUSED_LOG): the tool's own refusal, which marks the day. It never stores: one value is bad."""
        names = ("workout_key", "rpe", "pain", "pain_location", "sharp", "plan_id", "date", "clear")
        args = {name: arguments[name] for name in names if name in arguments}
        if args.get("pain_location") and args["pain_location"] not in ps.PAIN_LOCATIONS:
            args["pain_location"] = "?"  # refused as given, so " Calf " is not read as calf here
        if arguments.get("activity_id") is not None:
            return tool_errors.bad_input_text(ACTIVITY_PAIN_DETAIL)
        return self.feedback(**args)

    def feedback_by_date(
        self,
        workout_key: Any,
        rpe: Any,
        pain: Any,
        pain_location: Any,
        sharp: Any,
        plan_id: Any,
        date: Any,
        clear: bool,
    ) -> str:
        """log_feedback's date form (1.2.5): the effort and pain of a session that is not one of the server plan's
        own (a coach's workout on the Garmin calendar, another calendar workout, an unplanned session), one record
        per account and day, merged like a plan session's (ps.merge_feedback); clear removes that day's record. No
        plan is needed and no plan's feedback changes. On a day the active plan has sessions the answer names them
        (plan_sessions), so the one that was done can be logged with its key too."""
        try:
            if date is None or date == "":  # clear alone
                raise BadInput(CLEAR_ONLY_DETAIL)
            if str(workout_key or "").strip():
                raise BadInput("give workout_key (a plan session) or date (any other session), not both")
            if str(plan_id or "").strip():
                raise BadInput("plan_id goes with workout_key; leave it out with date")
            day = feedback_day(date, self._today())
            if clear:
                if not (rpe is None and pain is None and not pain_location and sharp is None):
                    raise BadInput("clear takes no rpe, pain, pain_location or sharp")
                values: Any = ()
            else:
                values = values_or_flag(rpe, pain, pain_location, sharp)
        except BadInput as exc:
            return tool_errors.bad_input_text(str(exc))
        store = None
        try:
            store = self._store()
            fp = store.history_account()
            if fp is None:  # like log_feedback for a plan session: the account the history index recorded only
                return no_account_text(store)
            if clear:
                before = rfd.holds_for(store, fp, self._today(), log)
                removed = store.clear_day_feedback(fp, day)
                rfd.forget(store, fp, rfd.FEEDBACK_SOURCES, day)
                after = rfd.holds_for(store, fp, self._today(), log)
                note = ds.cleared_note(NOTE_DAY_CLEARED if removed else NOTE_DAY_NOTHING, before, after)
                return sc.compact_json({"cleared": removed, "date": day.isoformat(), "note": note})
            got = store.day_feedback(fp, day, day)
            try:  # the record this call leaves, checked before the write (the store merges the same way)
                if isinstance(values, BadInput):
                    raise values
                merged = ps.merge_feedback(got[0] if got else None, *values)
            except (BadInput, ps.FeedbackError) as exc:
                return refused_feedback(exc, store, fp, day, self._today(), pain, sharp)
            row = store.get_plan(fp)  # the active plan first; its sessions of that day are named, never changed
            on_day = []
            if row is not None and row.get("status") == "active" and row.get("version_row"):
                on_day = [
                    str(s["key"])
                    for s in _all_sessions(row["version_row"].get("body"))
                    if s.get("date") == day.isoformat() and isinstance(s.get("key"), str)
                ]
            created = store.save_day_feedback(fp, day, *values)
        except (ps.StoreError, ValueError) as exc:
            log.warning("plans: log_feedback failed (%s)", type(exc).__name__)
            return _store_error_text(store) if store is not None else TEXT_DB
        rpe_v, pain_v, location, sharp_v = merged
        note = NOTE_DAY_PAIN if pain_v >= HOLD_PAIN or sharp_v else NOTE_DAY
        given, old, new = {"sharp": sharp}, got[0] if got else None, {"sharp": sharp_v}
        today = self._today()
        held = rfd.holds_after(store, fp, rfd.SOURCE_DATE, day, today, given, old, new, day == today, log)
        if sharp is True and sharp_v and "symptoms" not in held:  # reported in this call
            note = NOTE_DAY_SHARP
        elif held:  # logged before, today (1.4.5)
            note = NOTE_DAY_HELD[held]
        answer: Dict[str, Any] = {
            "stored": True,
            "updated": not created,
            "date": day.isoformat(),
            "rpe": rpe_v,
            "pain": pain_v,
            "pain_location": location,
            "sharp": sharp_v,
        }
        if on_day:
            answer["plan_sessions"] = sorted(on_day)
            note += " " + NOTE_DAY_PLAN
        answer["note"] = note
        return sc.compact_json(answer)
