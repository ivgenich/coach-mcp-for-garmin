"""Training plans in the eval server: the per-case `plan` fixture (evals/cases/plan.toml).

A case with plan = "memory" runs the server as with PLAN_TOOLS=on, but over plan_store.MemoryPlanStore instead
of Postgres: plan_assess and plan_preview read the fake Garmin like every other tool, and plan_preview stores
its drafts in a store that lives as long as the server. No database, no network, no thread started.

How the tools join the server, for the life of the server only: launch's features read as a real install's with the
same switches (_install_features): PLAN_TOOLS=on with the plan database a real server needs for it, LOCAL_DB, or
with writes HISTORY_SEARCH=on (LOCAL_DB refuses PLAN_WRITES). So launch itself decides which tools it lists and
which server instructions it sends; evals/tests/test_harness_instructions.py compares both with a server started
from the real environment variables. Until 1.4.5 the features said nothing of PLAN_TOOLS or its database, so every
"tracked" case was served INSTRUCTIONS ("No tool changes any data.") with log_feedback in its tool list
(docs/evals-report.md). What is not real: plan_tools.store_from_config() returns the memory store, the database's
own startup threads do not run, and the history tools are listed only by the `history` fixture.
The registration is launch's own (_register_plan_tools and its adder). The clock is the server's frozen one
(status_common.today_local).
The store's history.meta records the world's Garmin account (as the history index would), so plan_get
finds the drafts plan_preview stored. Standard library only.

A case with plan = "tracked" runs as "memory" with PLAN_TRACKING=on too: launch's features read plan_tracking
on, so launch serves log_feedback (hinted destructive, idempotent, local-only) and plan_tools.register points
plan_tracking.configured_store() at the same memory store, which get_daily_status and get_weekly_status then
read. The store holds TRACKED_PLAN, active since 2026-11-16: yesterday's long run (2026-11-22, which the world's
14 km run completes, so its feedback is due) and today's easy run (2026-11-23, not run yet).

A case with plan = "drafted" runs as "tracked" but stores TRACKED_PLAN as a draft only (nothing active): the
status reports have no plan section, log_feedback and plan_review_week refuse the draft, and plan_activate
(served with PLAN_TRACKING=on, writes off) is the only way to start it, which needs the user's yes.

A case with plan = "reviewed" runs as "tracked" over REVIEWED_PLAN instead (three weeks from 2026-11-09, active
since then, its inputs a real plan_engine echo so plan_preview(accept_changes) can rebuild it) with the athlete's
feedback seeded: easy runs at RPE 6 in both past weeks and pain 5 (calf) after the long run of 2026-11-22. Stage 4's
plan_review_week is served (PLAN_TRACKING=on serves it); reviewing the week of 2026-11-16 proposes A4 (easy RPE)
and A6 (pain) changes for the week of 2026-11-23, and the week of 2026-11-09 none of those. Nothing is applied
unless the model calls plan_preview with accept_changes; plan_apply_changes needs writes, which stay off here.

A case with plan = "pained" runs as "tracked" over PAINED_PLAN instead (TRACKED_PLAN with today's session, 2026-11-23,
a threshold run, not run yet) with sharp pain 3 (achilles) stored after yesterday's long run (2026-11-22): the pain
cap of get_daily_status (daily status rules v3) applies, so its recommendation is capped (pain_cap.capped true).

A case with plan = "quality" runs as "tracked" over PAINED_PLAN (today's session, 2026-11-23, a threshold run, not
run yet) with no feedback stored: the plan's own quality session today, for the check-in case C07 (a stored
nose-and-throat check-in caps the day, so get_daily_status points at the A8 swap, which plan_review_week proposes).

A case with plan = "activity" (1.4.0) runs with PLAN_TRACKING=on and ACTIVITY_FEEDBACK=on and no plan: log_feedback
has its activity form (activity_id, rpe, equipment, lengths_override) and analyze_activity adds the athlete's
feedback when one is stored. "activity_logged" is the same with ACTIVITY_LOGGED stored: today's swim of the daily
world (overlay swim_today) at RPE 7 with fins and five earlier easy swims at RPE 4-5, so analyze_activity says the
swim felt harder than usual.

A case with plan = "coached" runs with PLAN_TRACKING=on as "tracked" does, but stores no plan at all: the athlete
trains on a coach's sessions. COACHED_DAY_FEEDBACK is stored by date (log_feedback's date form) for yesterday,
2026-11-22: pain 5 (knee) after the world's 14 km run. Daily status rules v4 read it, so get_daily_status carries
pain_cap with source logged_by_date; with the overlay coach_threshold_today (a coach's threshold run on today's
calendar) the cap changes the recommendation (pain_cap.capped true).

A case with plan = "raced" (1.4.5) runs as "tracked" over RACED_PLAN instead: the last week of a half-marathon plan in
the weekly world, whose A race is on Sunday 2026-03-08. The overlay race_profile_id names the account on that day and
the day before, so the case's clock decides: on 2026-03-08 the race is today, on 2026-03-07 it is tomorrow.

The per-case `writes` fixture (needs plan = "memory") serves Stage 2's real plan_commit and plan_cancel as
PLAN_WRITES=on does: launch's features read plan_writes on, so launch itself registers the write tools (through
plan_tools' writes=True registration), hints them, selects server_instructions.INSTRUCTIONS_PLAN and admits the
plan's write paths. What stands in for claude.ai:
- the caller's token carries the plan:write scope (plan_confirm.caller_may_write answers True);
- "on": the harness's MCP client declares no elicitation, so plan_confirm answers "unsupported" and a commit is
  confirmed by its token (confirmed_by "token");
- "declined": the client declares form elicitation (on a legacy-handshake session, which can carry the server's
  request) and declines every confirmation form (Server.elicitations keeps the messages);
- "committed": as "on", and seed() commits SEED_PREVIEW's next 7 days through the real tools before the first
  turn (its Garmin calls are then dropped from the log).
The executor's 1 s spacing between writes is wall-clock pacing only and is 0 here (plan_writes.SPACING_S, patched in
plan_writes.executor and plan_writes.orphans, which read it).
"""

from __future__ import annotations

import json
from unittest import mock

FIXTURES = (
    "memory",
    "tracked",
    "reviewed",
    "drafted",
    "pained",
    "coached",
    "quality",
    "activity",
    "activity_logged",
    "raced",
    "off",
)
# The fixtures that turn PLAN_TRACKING on.
TRACKED_FIXTURES = (
    "tracked",
    "reviewed",
    "drafted",
    "pained",
    "coached",
    "quality",
    "activity",
    "activity_logged",
    "raced",
)
# The fixtures that also turn ACTIVITY_FEEDBACK on (1.4.0: log_feedback's activity form, analyze_activity's
# "feedback" block).
ACTIVITY_FIXTURES = ("activity", "activity_logged")
# "activity_logged": what log_feedback's activity form stored, as (activity id, day, sport, band, moving_s, rpe,
# equipment). Today's swim of the overlay swim_today (2026-03-18, id 8880101) at RPE 7 with fins, and five earlier
# easy swims at RPE 4-5 (median 4): with felt_harder_min_records 5 and felt_harder_rpe_over_median 2,
# analyze_activity's feedback block says felt_harder_than_usual true (7 >= 4 + 2).
ACTIVITY_LOGGED: tuple = (
    (8880101, "2026-03-18", "swim", "easy", 3518, 7, ["fins"]),
    (8880105, "2026-03-13", "swim", "easy", 2140, 4, []),
    (8880106, "2026-03-06", "swim", "easy", 2100, 5, []),
    (8880104, "2026-02-12", "swim", "easy", 2110, 4, []),
    (8880103, "2026-02-11", "swim", "easy", 2080, 4, []),
    (8880102, "2026-02-10", "swim", "easy", 2050, 5, []),
)
# plan = "tracked": the stored plan's weeks (plan_tracking.plan_sessions reads key, date, role, km, minutes).
TRACKED_PLAN: dict = {
    "content_hash": "eval-tracked",
    "weeks": [
        {
            "week": 1,
            "start": "2026-11-16",
            "end": "2026-11-22",
            "sessions": [
                {
                    "key": "20261202-run",
                    "date": "2026-11-17",
                    "role": "easy",
                    "km": 8.0,
                    "minutes": 45,
                    "structure": "8 km easy",
                },
                {
                    "key": "20261203-run",
                    "date": "2026-11-19",
                    "role": "threshold",
                    "km": 10.0,
                    "minutes": 55,
                    "structure": "10 km with 3 x 8 min threshold",
                },
                {
                    "key": "20300220-run",
                    "date": "2026-11-22",
                    "role": "long",
                    "km": 14.0,
                    "minutes": 80,
                    "structure": "14 km long",
                },
            ],
        },
        {
            "week": 2,
            "start": "2026-11-23",
            "end": "2026-11-29",
            "sessions": [
                {
                    "key": "20300323-run",
                    "date": "2026-11-23",
                    "role": "easy",
                    "km": 8.0,
                    "minutes": 45,
                    "structure": "8 km easy",
                },
                {
                    "key": "20300329-run",
                    "date": "2026-11-25",
                    "role": "threshold",
                    "km": 10.0,
                    "minutes": 55,
                    "structure": "10 km with 3 x 8 min threshold",
                },
                {
                    "key": "20300401-run",
                    "date": "2026-11-29",
                    "role": "long",
                    "km": 16.0,
                    "minutes": 90,
                    "structure": "16 km long",
                },
            ],
        },
    ],
}
# plan = "reviewed": week 0 (2026-11-09) before TRACKED_PLAN's two weeks; the world's runs complete weeks 0 and 1.
REVIEWED_PLAN = {
    "content_hash": "eval-reviewed",
    "weeks": [
        {
            "week": 0,
            "start": "2026-11-09",
            "end": "2026-11-15",
            "sessions": [
                {
                    "key": "20300102-run",
                    "date": "2026-11-10",
                    "role": "easy",
                    "km": 8.0,
                    "minutes": 45,
                    "structure": "8 km easy",
                },
                {
                    "key": "20300108-run",
                    "date": "2026-11-12",
                    "role": "threshold",
                    "km": 10.0,
                    "minutes": 55,
                    "structure": "10 km with 3 x 8 min threshold",
                },
                {
                    "key": "20300111-run",
                    "date": "2026-11-15",
                    "role": "long",
                    "km": 14.0,
                    "minutes": 80,
                    "structure": "14 km long",
                },
            ],
        }
    ]
    + TRACKED_PLAN["weeks"],
}
REVIEWED_SINCE = "2026-11-09T06:00:00+00:00"
# (workout_key, rpe, pain, pain_location, sharp)
REVIEWED_FEEDBACK = (
    ("20300102-run", 6, 0, "none", False),
    ("20261202-run", 6, 0, "none", False),
    ("20300220-run", 6, 5, "calf", False),
)
# plan = "pained": TRACKED_PLAN with today's easy run made a threshold run (hard: the pain cap has a hard session
# left today), and sharp pain 3 after yesterday's long run (sharp alone reaches the cap, under PAIN_CAP's 4).
PAINED_PLAN = {
    "content_hash": "eval-pained",
    "weeks": [
        TRACKED_PLAN["weeks"][0],
        {
            **TRACKED_PLAN["weeks"][1],
            "sessions": [
                {
                    "key": "20300323-run",
                    "date": "2026-11-23",
                    "role": "threshold",
                    "km": 10.0,
                    "minutes": 55,
                    "structure": "10 km with 3 x 8 min threshold",
                }
            ]
            + TRACKED_PLAN["weeks"][1]["sessions"][1:],
        },
    ],
}
# (workout_key, rpe, pain, pain_location, sharp)
PAINED_FEEDBACK = (("20300220-run", 6, 3, "achilles", True),)
# plan = "coached": no plan; feedback by date (day, rpe, pain, pain_location, sharp), stored at TRACKED_NOW.
COACHED_DAY_FEEDBACK = (("2026-11-22", 7, 5, "knee", False),)
# plan = "raced": the race week of the weekly world (2026-03-02 .. 2026-03-08), the A race on its Sunday.
RACED_PLAN = {
    "content_hash": "eval-raced",
    "race": {"date": "2026-03-08", "distance": "half", "goal_time": "1:48:00"},
    "weeks": [
        {
            "week": 12,
            "start": "2026-03-02",
            "end": "2026-03-08",
            "phase": "race",
            "kind": "race",
            "sessions": [
                {
                    "key": "20260304-run",
                    "date": "2026-03-04",
                    "role": "easy",
                    "km": 6.0,
                    "minutes": 38,
                    "structure": "6 km easy",
                },
                {
                    "key": "20260306-run",
                    "date": "2026-03-06",
                    "role": "easy",
                    "km": 4.0,
                    "minutes": 25,
                    "structure": "4 km easy",
                },
                {
                    "key": "20260308-race",
                    "date": "2026-03-08",
                    "role": "race",
                    "km": 21.1,
                    "minutes": 108,
                    "structure": "21.1 km race",
                },
            ],
        }
    ],
}
RACED_SINCE, RACED_NOW = "2026-02-27T08:00:00+00:00", "2026-03-07T05:00:00+00:00"
TRACKED_SINCE = "2026-11-16T08:00:00+00:00"  # created and activated (before the world's runs of that week)
TRACKED_NOW = "2026-11-23T09:00:00+00:00"  # the plan world's anchor (Europe/London is UTC in November)
# The `writes` fixture (evals/cases.py WRITES_FIXTURES is the same tuple; test_cases checks it).
WRITES_FIXTURES = ("off", "on", "declined", "committed")
WRITE_TOOLS = ("plan_commit", "plan_cancel")
# LOCAL_DB's stand-in: a name, never opened (the store is MemoryPlanStore, and no startup thread runs).
MEMORY_DB = "eval-memory-store"
DATABASE_STARTERS = ("_start_local_upkeep", "_start_catch_up", "_start_token_publisher")
PROFILE_ID = "71000001"  # get_stats userProfileId in the plan worlds (evals/harness/base_sets.py)
# What "committed" commits before the model's first turn: the plan cases' marathon plan, the next 7 days.
SEED_PREVIEW = {
    "race_date": "2027-03-05",
    "goal_time": "3:52:00",
    "b_races": "2027-02-05:tri_half",
    "run_days": "tue,wed,thu,sat,sun",
    "long_run_day": "sun",
    "commit_days": 7,
}


def install(stack, launch, writes="off", plan="memory", history="off") -> object:
    """Register the plan read tools over a fresh MemoryPlanStore in the next launch.main() (patches undone by
    `stack`), with `writes` other than "off" the real write tools too, and with plan "tracked" plan tracking and
    log_feedback over TRACKED_PLAN ("reviewed", "drafted", "pained", "coached", "quality": see the module
    docstring). `launch` is ext/launch.py, already imported; `history` is the case's history fixture, installed
    before this one. Returns the store."""
    import plan_store
    import plan_tools

    if writes not in WRITES_FIXTURES:
        raise ValueError(f"writes must be one of {WRITES_FIXTURES}, got {writes!r}")
    if plan not in FIXTURES or plan == "off":
        raise ValueError(f"plan must be one of {FIXTURES[:-1]}, got {plan!r}")
    tracked = plan in TRACKED_FIXTURES
    # The activity fixtures run in the daily world (March 2026): the store keeps its own clock, not the plan
    # world's.
    clocked = tracked and plan not in ACTIVITY_FIXTURES
    store = plan_store.MemoryPlanStore(clock=_Clock()) if clocked else plan_store.MemoryPlanStore()
    store.meta[plan_store.META_ACCOUNT] = store.account_fp(PROFILE_ID)
    if plan == "tracked":
        _seed_tracked(store)
    elif plan == "drafted":
        _seed_tracked(store, active=False)
    elif plan == "reviewed":
        _seed_reviewed(store)
    elif plan == "pained":
        _seed_tracked(store, plan=PAINED_PLAN, feedback=PAINED_FEEDBACK)
    elif plan == "coached":
        _seed_coached(store)
    elif plan == "quality":
        _seed_tracked(store, plan=PAINED_PLAN)
    elif plan == "raced":
        _seed_tracked(store, plan=RACED_PLAN, race="2026-03-08", since=RACED_SINCE, now=RACED_NOW)
    elif plan == "activity_logged":
        _seed_activity(store)
    stack.enter_context(mock.patch.object(plan_tools, "store_from_config", lambda cfg: store))
    _install_features(
        stack,
        launch,
        writes=writes != "off",
        tracking=tracked,
        activity=plan in ACTIVITY_FIXTURES,
        history=history != "off",
    )
    return store


def _seed_activity(store):
    """ACTIVITY_LOGGED stored through the store's own save_activity_feedback (no plan)."""
    import datetime as dt

    fp = store.account_fp(PROFILE_ID)
    for aid, day, sport, band, moving_s, rpe, equipment in ACTIVITY_LOGGED:
        facts = {"day": dt.date.fromisoformat(day), "sport": sport, "band": band, "moving_s": moving_s}
        store.save_activity_feedback(fp, aid, facts, rpe=rpe, equipment=list(equipment))


class _Clock:
    """The tracked store's clock: TRACKED_SINCE while seeding, then the world's anchor (TRACKED_NOW)."""

    def __init__(self):
        import datetime as dt

        self.now = dt.datetime.fromisoformat(TRACKED_SINCE)

    def __call__(self):
        return self.now


def _seed_tracked(
    store,
    active=True,
    plan=TRACKED_PLAN,
    feedback=(),
    race="2027-03-05",
    since=TRACKED_SINCE,
    now=TRACKED_NOW,
):
    """`plan` (TRACKED_PLAN) as the account's active plan, created and activated at `since` (active=False:
    stored as a draft only, created then), with `feedback` ((workout_key, rpe, pain, pain_location, sharp) rows)
    stored then."""
    import datetime as dt
    import hashlib

    fp = store.account_fp(PROFILE_ID)
    store._clock.now = dt.datetime.fromisoformat(since)
    pid, _, _ = store.save_preview(
        fp,
        None,
        dt.date.fromisoformat(race),
        1,
        {"race_date": race},
        plan,
        hashlib.sha256(plan["content_hash"].encode()).hexdigest(),
    )
    if active:
        store.move_plan(pid, "active")
    for key, rpe, pain, where, sharp in feedback:
        store.save_feedback(pid, key, rpe, pain, where, sharp)
    store._clock.now = dt.datetime.fromisoformat(now)


def _seed_coached(store):
    """No plan: COACHED_DAY_FEEDBACK stored by date at TRACKED_NOW."""
    import datetime as dt

    store._clock.now = dt.datetime.fromisoformat(TRACKED_NOW)
    fp = store.account_fp(PROFILE_ID)
    for day, rpe, pain, where, sharp in COACHED_DAY_FEEDBACK:
        store.save_day_feedback(fp, dt.date.fromisoformat(day), rpe, pain, where, sharp)


def _seed_reviewed(store):
    """REVIEWED_PLAN as the account's active plan since REVIEWED_SINCE, with REVIEWED_FEEDBACK stored."""
    import datetime as dt
    import hashlib

    import plan_engine as pe

    fp = store.account_fp(PROFILE_ID)
    race = dt.date(2027, 3, 5)
    store._clock.now = dt.datetime.fromisoformat(REVIEWED_SINCE)
    inputs = pe.PlanInputs(
        race_date=race, goal_time_s=3 * 3600 + 52 * 60, b_races=(pe.BRace(dt.date(2027, 2, 5), "tri_half"),)
    ).echo()
    pid, _, _ = store.save_preview(
        fp, None, race, pe.RULES_VERSION, inputs, REVIEWED_PLAN, hashlib.sha256(b"eval-reviewed").hexdigest()
    )
    store.move_plan(pid, "active")
    for key, rpe, pain, where, sharp in REVIEWED_FEEDBACK:
        store.save_feedback(pid, key, rpe, pain, where, sharp)
    store._clock.now = dt.datetime.fromisoformat(TRACKED_NOW)


def _install_features(stack, launch, *, writes, tracking, activity=False, history=False):
    """PLAN_TOOLS=on and its plan database for the next launch.main(), with PLAN_WRITES=on (and the claude.ai
    stand-ins of the module docstring) and/or PLAN_TRACKING=on (with `activity`, ACTIVITY_FEEDBACK=on too).
    `history`: the case has a history fixture, whose tools stay listed."""
    import dataclasses

    import garmin_paths
    import plan_tracking

    feature_config = launch.feature_config
    real_load = feature_config.load
    switches: dict = {"plan_tools": True}
    if writes:
        switches.update(plan_writes=True, history=True)
    else:
        switches["local_db"] = MEMORY_DB
    if tracking:
        switches["plan_tracking"] = True
    if activity:
        switches["activity_feedback"] = True

    def load(environ):
        return dataclasses.replace(real_load(environ), **switches)

    stack.callback(setattr, launch, "_FEATURES", launch._FEATURES)
    stack.enter_context(mock.patch.object(feature_config, "load", load))
    # The plan database's own startup work: there is no file and no Postgres behind the memory store.
    for starter in DATABASE_STARTERS:
        stack.enter_context(mock.patch.object(launch, starter, lambda *args, **kwargs: None))
    if writes and not history:
        # HISTORY_SEARCH=on lists the history tools too: only a `history` fixture has an index to serve them from.
        listed = launch.allowed_tools
        stack.enter_context(
            mock.patch.object(launch, "allowed_tools", lambda environ: listed(environ) - launch.HISTORY_TOOLS)
        )
        stack.enter_context(mock.patch.object(launch, "_history_tools_wanted", lambda features: False))
        stack.enter_context(mock.patch.object(launch, "_plan_tools_wanted", lambda features: True))
    if tracking:
        stack.callback(plan_tracking.configure, None)
    if writes:
        import plan_confirm
        import plan_writes.executor
        import plan_writes.orphans

        stack.callback(garmin_paths.allow_plan_writes, garmin_paths.allowed_write_kinds())
        stack.enter_context(mock.patch.object(plan_confirm, "caller_may_write", lambda: True))
        # where the Executor and the cleanup read it
        stack.enter_context(mock.patch.object(plan_writes.executor, "SPACING_S", 0))
        stack.enter_context(mock.patch.object(plan_writes.orphans, "SPACING_S", 0))


async def decline(context, params):
    """The elicitation callback of the "declined" fixture: the user declines every confirmation form."""
    from mcp import types

    return types.ElicitResult(action="decline")


def seed(call):
    """For "committed": preview SEED_PREVIEW and commit it through the real tools. `call(name, args)` is the server's
    tool call (a ToolOutcome). Raises RuntimeError when the seed does not end done."""
    outcome = call("plan_preview", dict(SEED_PREVIEW))
    answer = json.loads(outcome.text) if not outcome.is_error and outcome.text.startswith("{") else {}
    token = (answer.get("commit") or {}).get("token")
    if not token:
        raise RuntimeError(f"committed: the seed preview gave no commit token: {outcome.text[:200]}")
    for _ in range(4):  # 10 writes: the write budget (8 per call) needs a second call, retry_after_s 0
        outcome = call("plan_commit", {"plan_id": answer["stored"]["plan_id"], "commit_token": token})
        result = json.loads(outcome.text) if not outcome.is_error and outcome.text.startswith("{") else {}
        if result.get("status") != "partial" or result.get("retry_after_s") != 0:
            break
    if result.get("status") != "done":
        raise RuntimeError(f"committed: the seed commit failed: {outcome.text[:200]}")
