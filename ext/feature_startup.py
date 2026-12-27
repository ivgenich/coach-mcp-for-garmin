"""The optional features' startup pieces that launch.py runs in the app (feature_config; both features off by
default, and then nothing here runs).

launch._setup_features() calls these in its order: the call guard (build_guard), the history forget
(forget_history), and the background threads: the catch-up (start_catch_up), the token publisher for the
worker (start_token_publisher), the cleanup of a token a full-mode history setup left behind
(start_token_cleanup) and the check-in table (start_checkin_setup), or with CHECKIN off the check-ins' 90 days
(start_checkin_retention); with LOCAL_DB the local database's upkeep (start_local_upkeep). run_role() runs worker.py or enqueue.py instead of the server. Nothing here reads
launch.py's module state: launch passes the call guard, the telemetry module and the refresh hook in, so a
test that sets launch._GUARD or patches launch._start_catch_up sees the same behaviour as before the split.

The features' modules are imported only when a feature is on, so the server starts without their packages.
Log lines go to the garmin_ext.launch logger, as they did inside launch.py.
"""

from __future__ import annotations

import datetime
import importlib
import importlib.util
import logging
import sys
import threading
import time

import garmin_guard
import status_common

log = logging.getLogger("garmin_ext.launch")


def has_module(name):
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):  # a missing parent package
        return False


def optional(name):
    """Import one of the features' modules (a sibling in ext/), or None with one log line naming it."""
    try:
        return importlib.import_module(name)
    except Exception as exc:  # noqa: BLE001 - a feature's module never stops the server
        log.error("feature: cannot import %s (%s); the feature stays off", name, type(exc).__name__)
        return None


def _adder(app):
    """adder(fn, name=None, description=None, **kwargs): registers one tool with app.tool(**kwargs), through
    upstream's filter and the read-only gate, like this repo's other tools."""

    def adder(fn, name=None, description=None, **kwargs):
        if name is not None:
            kwargs["name"] = name
        if description is not None:
            kwargs["description"] = description
        return app.tool(**kwargs)(fn)

    return adder


def history_tools_wanted(features):
    """True when the history tools are registered: HISTORY_SEARCH=on, ROLE=app, not while forgetting."""
    return features.serves_history_tools and not features.history_forget


def register_history_tools(app, features):
    """history_tools.register(adder, features); adder(fn, name=None, description=None, **kwargs) registers
    one tool through upstream's filter and the read-only gate, like this repo's other tools. A failure
    leaves the tools out and the server up."""
    module = optional("history_tools")
    if module is None:
        return

    adder = _adder(app)
    try:
        module.register(adder, features)
    except Exception as exc:  # noqa: BLE001
        log.error("history search: the tools could not be registered (%s)", type(exc).__name__)


def local_db(features):
    """LOCAL_DB's file path (feature_config allows it only over stdio, without Postgres), or None."""
    return features.local_db or None


def plan_tools_wanted(features):
    """True when the plan read tools are registered: PLAN_TOOLS=on (feature_config allows it only with
    HISTORY_SEARCH=on or LOCAL_DB, GARMIN_AUTH=full and ROLE=app) and the history tools are registered too, or
    LOCAL_DB is set (no history tools there)."""
    if not features.plan_tools:
        return False
    if local_db(features):
        return features.role == "app"
    return history_tools_wanted(features)


def register_plan_tools(app, features, get_client, guard=None):
    """plan_tools.register(adder, features, get_client, writes=features.plan_writes, guard=guard), with the same
    adder as register_history_tools; guard gives the call guard (log_feedback's activity form guards its one
    Garmin read with it). A failure leaves the tools out and the server up."""
    module = optional("plan_tools")
    if module is None:
        return

    adder = _adder(app)
    try:
        module.register(adder, features, get_client, writes=bool(features.plan_writes), guard=guard)
    except Exception as exc:  # noqa: BLE001
        log.error("training plans: the tools could not be registered (%s)", type(exc).__name__)


def checkin_wanted(features):
    """True when the check-in tools are registered: CHECKIN=on (feature_config allows it only with ROLE=app and a
    valid DATABASE_URL or LOCAL_DB, in either Garmin mode and without HISTORY_SEARCH), not while forgetting."""
    return (
        features.serves_checkin
        and (bool(features.database_url_set) or bool(local_db(features)))
        and not features.history_forget
    )


def register_checkin_tools(app, features, get_client, guard=None, key_mode=False):
    """checkin_tools.register(adder, features, get_client, guard=guard, key_mode=key_mode), with the same adder as
    register_history_tools. A failure leaves the tools out and the server up."""
    module = optional("checkin_tools")
    if module is None:
        return

    adder = _adder(app)
    try:
        module.register(adder, features, get_client, guard=guard, key_mode=key_mode)
    except Exception as exc:  # noqa: BLE001
        log.error("check-in: the tools could not be registered (%s)", type(exc).__name__)


CHECKIN_RETENTION_FAILED = "check-in: the 90-day deletion at startup failed (%s)"

# 1.4.1 review C2: a database that was not up at the first try (Railway, Render, an external DATABASE_URL: only
# Compose waits for it) left the tables uncreated until the next start, and the tools answered "still starting".
# The setup threads now try again after these waits (seconds), then every SETUP_RETRY_EVERY_S, until one works.
SETUP_RETRY_S = (5, 15, 60)
SETUP_RETRY_EVERY_S = 300
_SETUP_STOP = threading.Event()


def _retry_wait(seconds):
    """Wait `seconds` before the next setup attempt; True means stop trying (a test seam)."""
    return _SETUP_STOP.wait(seconds)


def retry_setup(attempt):
    """Call attempt() until it returns True (done): again after SETUP_RETRY_S, then every SETUP_RETRY_EVERY_S.
    attempt logs its own failure (one WARNING line, the type only) and returns True also for a failure no retry
    can mend (a module missing from the image). False when told to stop (_retry_wait)."""
    tries = 0
    while not attempt():
        wait = SETUP_RETRY_S[tries] if tries < len(SETUP_RETRY_S) else SETUP_RETRY_EVERY_S
        tries += 1
        if _retry_wait(wait):
            return False
    return True


def _label(exc):
    """A failure's log label: StoreError's label() (SQLSTATE and class), else the class name. Never its text."""
    labeller = getattr(exc, "label", None)
    return labeller() if callable(labeller) else type(exc).__name__


def start_checkin_setup(features):
    """CHECKIN=on: create the check-in table (checkin_store.PgCheckinStore.migrate(): schema history, history.meta
    and history.checkins, all idempotent; with LOCAL_DB the local file's store, whose migrate() does nothing), then
    delete every account's check-ins past their 90 days (retention()),
    in a background thread, so the server starts at once. The app runs it whether or not HISTORY_SEARCH is on: no
    worker is needed. A failure is one WARNING line (its type only) and the table is tried again (retry_setup);
    until then the tools answer that the database is starting or did not answer."""
    made = []

    def attempt():
        try:
            if local_db(features):
                import local_db as ldb

                store = ldb.store("checkin", local_db(features))
            else:
                import checkin_store

                store = checkin_store.PgCheckinStore(features.database_url)
            store.migrate()
            log.info("check-in: on")
        except Exception as exc:  # noqa: BLE001
            log.warning("check-in: the table could not be created (%s)", _label(exc))
            return isinstance(exc, ImportError)
        made.append(store)
        return True

    def run():
        if not retry_setup(attempt) or not made:
            return
        try:
            made[0].retention()
        except Exception as exc:  # noqa: BLE001 - the tools delete old records on every read and write too
            log.warning(CHECKIN_RETENTION_FAILED, _label(exc))

    thread = threading.Thread(target=run, name="checkin-setup", daemon=True)
    thread.start()
    return thread


def start_checkin_retention(features, *, has_module=has_module):
    """The app with CHECKIN off and DATABASE_URL set: delete every account's check-ins past their 90 days that an
    earlier CHECKIN=on run stored (checkin_store.PgCheckinStore.retention(only_if_present=True): nothing when
    history.checkins is not there, and the table is never created), in a daemon thread so the server starts at
    once. Without the database driver (`has_module("psycopg")` false) it cannot reach the database and does
    nothing (start_token_cleanup's line already asks for a HISTORY=1 build). A failure is one fixed WARNING line (CHECKIN_RETENTION_FAILED, its type only) and
    never stops the server."""
    if not has_module("psycopg"):
        return None
    dsn = features.database_url

    def run():
        try:
            import checkin_store

            checkin_store.PgCheckinStore(dsn).retention(only_if_present=True)
        except Exception as exc:  # noqa: BLE001 - nothing may stop the server
            log.warning(CHECKIN_RETENTION_FAILED, _label(exc))

    thread = threading.Thread(target=run, name="checkin-retention", daemon=True)
    thread.start()
    return thread


def analysis_wanted(features):
    """True when get_metric_trend is registered and analyze_activity stores its results: ANALYSIS_STORE=on with a
    valid DATABASE_URL or LOCAL_DB, ROLE=app, not while forgetting."""
    return (
        features.serves_analysis
        and (bool(features.database_url_set) or bool(local_db(features)))
        and not features.history_forget
    )


def register_analysis_tools(app, features, get_client, guard=None, key_mode=False):
    """analysis_tools.register(adder, features, get_client, guard=guard, key_mode=key_mode), with the same adder as
    register_history_tools. A failure leaves the tool out and the server up."""
    module = optional("analysis_tools")
    if module is None:
        return

    adder = _adder(app)
    try:
        module.register(adder, features, get_client, guard=guard, key_mode=key_mode)
    except Exception as exc:  # noqa: BLE001
        log.error("analysis store: the tool could not be registered (%s)", type(exc).__name__)


ANALYSIS_RETENTION_FAILED = "analysis store: the deletion past the retention at startup failed (%s)"


ANALYSIS_REDERIVE_BATCH = 100  # rows re-derived per store call by the app without a worker
ANALYSIS_REDERIVE_ROUNDS = 50  # at most this many batches at a start (5,000 rows); the rest at the next start
ANALYSIS_REDERIVE_FAILED = "analysis store: re-deriving the stored analyses failed (%s)"


def rederive_without_worker(store, *, batch=ANALYSIS_REDERIVE_BATCH, rounds=ANALYSIS_REDERIVE_ROUNDS):
    """With no history worker (HISTORY_SEARCH off, or LOCAL_DB), nothing else re-derives the stored analyses after
    a rules or metrics version change, and get_metric_trend would list each as older_rules_not_rederived_yet for
    good. Re-derive the rows of every account that has stale ones (store.stale_accounts: often no account is
    recorded here, as only the history worker and the local plan tools record one) from their extracts
    (analysis_store.rederive_rows: no Garmin call, no account's data shown), `batch` at a time, at most `rounds`
    batches in all; every row is re-derived or deleted, so each batch moves on. Nothing while another Garmin
    account is flagged. The number re-derived. Never raises: a failure is one WARNING line (its type only)."""
    try:
        import analysis_store
        import analysis_trend

        analyzer = analysis_store.analyzer()
        _fp, mismatch = store.recorded_account()
        if mismatch or analyzer is None:
            return 0
        done = deleted = 0
        left = rounds
        for fp in store.stale_accounts(analyzer.rules_version, analysis_trend.METRICS_VERSION):
            while left > 0:
                left -= 1
                out = analysis_store.rederive_rows(store, fp, analyzer, batch)
                done, deleted = done + out["rederived"], deleted + out["deleted"]
                if out["seen"] < batch:
                    break
    except Exception as exc:  # noqa: BLE001 - the trend then lists the rows as not re-derived yet
        log.warning(ANALYSIS_REDERIVE_FAILED, _label(exc))
        return 0
    if done or deleted:
        log.info("analysis store: re-derived %d stored analysis(es), deleted %d", done, deleted)
    return done


def start_analysis_setup(features):
    """ANALYSIS_STORE=on: create the analysis table (analysis_store.PgAnalysisStore.migrate(), idempotent; with
    LOCAL_DB the local file's store), then
    delete every account's analyses past the history's retention, in a background thread, so the server starts at
    once. No worker is needed for the table. A failure is one WARNING line (its type only) and the table is tried
    again (retry_setup). Without history search there is no worker: the same thread then re-derives the stored
    analyses of an older rules or metrics version (rederive_without_worker)."""
    made = []
    import workout_copies  # the planned workouts' copies beside the analyses: same switch, startup and retention

    def attempt():
        try:
            if local_db(features):
                import local_db as ldb

                store = ldb.store("analysis", local_db(features))
            else:
                import analysis_store

                store = analysis_store.PgAnalysisStore(features.database_url)
            store.migrate()
            workout_copies.migrate_beside(store)
            log.info("analysis store: on")
        except Exception as exc:  # noqa: BLE001
            log.warning("analysis store: the table could not be created (%s)", _label(exc))
            return isinstance(exc, ImportError)
        made.append(store)
        return True

    def run():
        if not retry_setup(attempt) or not made:
            return
        try:
            made[0].retention()
            workout_copies.retention_beside(made[0])
        except Exception as exc:  # noqa: BLE001 - every save and read deletes old rows too
            log.warning(ANALYSIS_RETENTION_FAILED, _label(exc))
        if not features.history:  # with history search the worker's daily sweep re-derives them
            rederive_without_worker(made[0])

    thread = threading.Thread(target=run, name="analysis-setup", daemon=True)
    thread.start()
    return thread


def start_analysis_retention(features, *, has_module=has_module):
    """The app with ANALYSIS_STORE off and DATABASE_URL set: delete the analyses past the retention that an earlier
    run stored (retention(only_if_present=True): nothing when the table is not there; it is never created), in a
    daemon thread. Without the database driver it does nothing. A failure is one fixed WARNING line."""
    if not has_module("psycopg"):
        return None
    dsn = features.database_url

    def run():
        try:
            import analysis_store

            import workout_copies

            store = analysis_store.PgAnalysisStore(dsn)
            store.retention(only_if_present=True)
            workout_copies.retention_beside(store, only_if_present=True)
        except Exception as exc:  # noqa: BLE001 - nothing may stop the server
            log.warning(ANALYSIS_RETENTION_FAILED, _label(exc))

    thread = threading.Thread(target=run, name="analysis-retention", daemon=True)
    thread.start()
    return thread


def build_guard(features, environ):
    """The process's GarminGuard: on the Postgres shared state (garmin_guard_pg.PgSharedState, live=True: the
    live path answers from memory and writes in the background) with HISTORY_SEARCH=on, else in memory. A
    shared state that cannot be built falls back to memory with one log line."""
    zone = (environ.get("REPORT_TZ") or "").strip() or None
    state = None
    if features.history and features.database_url_set:
        module = optional("garmin_guard_pg")
        if module is not None:
            try:
                state = module.PgSharedState(features.database_url, status_common.zone(zone), live=True)
            except Exception as exc:  # noqa: BLE001
                log.warning(
                    "call guard: the shared state could not be opened (%s); this process's copy is used",
                    type(exc).__name__,
                )
                state = None
    # Its table is created by the history startup thread (start_catch_up), after history_store's migrations.
    return garmin_guard.GarminGuard(state, zone=zone)


FORGET_REFUSED_LIVE = (
    "history forget: REFUSED, nothing was removed: %d workout(s) the training plans wrote to Garmin may still be "
    "on the calendar, and forgetting drops the plan records (and the install tag) that find them. Run "
    "`python ext/launch.py --plan-cleanup` first (docs/training-plan.md), then redeploy with HISTORY_FORGET=yes "
    "still set"
)
FORGET_UNCHECKED = (
    "history forget: FAILED, nothing was removed: the training plans' workouts on Garmin could not "
    "be counted (%s); check DATABASE_URL and the Postgres service, then redeploy with "
    "HISTORY_FORGET=yes still set"
)


def live_plan_workouts(features):
    """How many workouts the training plans still have on Garmin that `--plan-cleanup` would delete
    (plan_store.live_workouts(on_or_after=today): unlinked, today or later); 0 when the plan module, its
    database driver or its tables are not there. Raises when the database does not answer."""
    try:
        module = importlib.import_module("plan_store")
        store = module.PgPlanStore(features.database_url)
    except ImportError:
        return 0
    if not store.ready():
        return 0
    try:
        today = status_common.today_local(status_common.zone())
    except ValueError:  # REPORT_TZ unset or unknown: a day earlier counts more, never fewer
        today = datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=1)
    return int(store.live_workouts(on_or_after=today))


def forget_history(features):
    """HISTORY_FORGET=yes: delete the stored history before anything uses the database: history_store's
    forget_all() (the schema with the days, weeks, jobs and vectors), then history_retrieval.forget() and
    history_embed.forget_caches() where those modules are in the image. Logs what each step removed (fixed
    texts), then how to finish. Never raises: a failed step is one ERROR line, and True only when every step
    worked.

    Refused first (one ERROR line, nothing removed, False) while the training plans have workouts on Garmin
    (live_plan_workouts() > 0): the dropped schema holds their records and the install tag --plan-cleanup
    --orphans needs to find them, so the owner runs --plan-cleanup first."""
    try:
        live = live_plan_workouts(features)
    except Exception as exc:  # noqa: BLE001
        log.error(FORGET_UNCHECKED, type(exc).__name__)
        return False
    if live > 0:
        log.error(FORGET_REFUSED_LIVE, live)
        return False
    removed, ok = [], True
    steps = (
        ("history_store", lambda m: m.PgHistoryStore(features.database_url).forget_all()),
        ("history_retrieval", lambda m: m.forget(features)),
        ("history_embed", lambda m: m.forget_caches()),
    )
    for module_name, step in steps:
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            if module_name == "history_store":
                log.error("history forget: FAILED (the history modules are not in this image); build it with HISTORY=1")
                return False
            continue
        try:
            removed.append(removed_text(step(module), module_name))
        except Exception as exc:  # noqa: BLE001
            ok = False
            log.error(
                "history forget: FAILED in %s (%s); check DATABASE_URL and the Postgres service, then "
                "redeploy with HISTORY_FORGET=yes still set",
                module_name,
                type(exc).__name__,
            )
            if module_name == "history_store":
                return False
    log.warning("history forget: removed %s", "; ".join(r for r in removed if r) or "nothing (already empty)")
    if ok:
        log.warning(
            "history forget: done. Now delete HISTORY_FORGET from the app and the worker; with "
            "HISTORY_SEARCH=on the history is built again from Garmin. Postgres backups may still hold "
            "copies: check your Railway backup settings (docs/history-search.md#forgetting)"
        )
    return ok


def removed_text(result, default):
    """A log text for what a forget step returned: names (str, list of str, dict keys) or `default`."""
    if isinstance(result, str):
        return result[:200]
    if isinstance(result, dict):
        return ", ".join(f"{k}: {v}" for k, v in sorted(result.items()) if isinstance(v, (int, str)))[:400]
    if isinstance(result, (list, tuple)):
        return ", ".join(str(x) for x in result if isinstance(x, (str, int)))[:400]
    return default


def start_catch_up(features, guard, telemetry):
    """With history search on, the app's history startup, in a background thread so the server starts at
    once: the migrations in a fixed order (history_store's, then the shared guard state's of `guard`, then
    the job queue's), then the catch-up jobs: enqueue.catch_up(), which gets `telemetry` and enqueues
    history_jobs.scheduled_jobs() once, in one transaction (the sweep, a rebuild after a version change, the
    analysis sweep). A failure is one WARNING line (its type only), and the whole startup is tried again
    (retry_setup: every step is safe to run again), so the tables are there once the database answers; so is an
    enqueue that failed after the migrations worked (catch_up answers "failed")."""
    guard_state = getattr(guard, "_state", None)

    def attempt():
        try:
            import enqueue
            import history_store
            import jobqueue

            store = history_store.PgHistoryStore(features.database_url)
            store.migrate()
            migrate_guard = getattr(guard_state, "migrate", None)
            if migrate_guard is not None:
                migrate_guard()
            queue = jobqueue.PgJobQueue(features.database_url, application_name="coach-mcp-app")
            queue.migrate()
            today = datetime.datetime.now(status_common.zone()).date()
            out = enqueue.catch_up(queue, today, store=store, telemetry=telemetry)
            if isinstance(out, dict) and out.get("failed"):
                return False  # the enqueue failed after the migrations (catch_up logged it): the whole step again
            added = out.get("added") if isinstance(out, dict) else None
            log.info("history search: startup catch-up enqueued %s jobs", added if isinstance(added, int) else "the")
        except Exception as exc:  # noqa: BLE001
            log.warning("history search: the startup catch-up could not be enqueued (%s)", type(exc).__name__)
            return isinstance(exc, ImportError)
        return True

    def run():
        retry_setup(attempt)

    thread = threading.Thread(target=run, name="history-catch-up", daemon=True)
    thread.start()
    return thread


LOCAL_BIND_WAIT_S = 15 * 60  # the account was not read (Garmin did not answer, or named none): try again this soon
LOCAL_CLIENT_WAIT_S = 60.0  # the first round waits up to this long for upstream's Garmin client (made after we start)
LOCAL_CLIENT_POLL_S = 0.25
LOCAL_UPKEEP_S = 24 * 3600  # the daily round: finished plans and every store's retention
LOCAL_UPKEEP_FAILED = "local database: the upkeep failed (%s)"


def _local_today():
    try:
        return status_common.today_local(status_common.zone())
    except ValueError:  # REPORT_TZ unset or unknown: UTC
        return datetime.datetime.now(datetime.timezone.utc).date()


def _local_garmin_client():
    """upstream's logged-in Garmin client (courses.garmin_client), as the tools get it; None without one."""
    try:
        from garmin_mcp import courses
    except Exception:  # noqa: BLE001
        return None
    return getattr(courses, "garmin_client", None)


def local_profile_id(guard, get_client=_local_garmin_client, today=_local_today):
    """The signed-in Garmin profile id from today's daily summary (get_stats), else yesterday's, or None: one or
    two Garmin reads through the call guard, as a tool call's. Never raises; a failure is None."""
    client = get_client()
    if client is None:
        return None
    import daily_status
    import tool_errors

    day = today()
    for when in (day, day - datetime.timedelta(days=1)):
        group = None
        try:
            if guard is not None:
                guard.before_call(garmin_guard.TOOL)
                guard.live_call_started()
            try:
                stats = client.get_stats(when.isoformat())
            except Exception as exc:  # noqa: BLE001 - classified for the guard; never its text
                group = tool_errors.classify_exception(exc)[0]
                stats = None
            finally:
                if guard is not None:
                    guard.live_call_finished()
                    guard.after_outcome(garmin_guard.TOOL, group)
        except Exception:  # noqa: BLE001 - the guard refused (a cooldown): try at the next round
            return None
        if group is not None and group != tool_errors.NO_DATA:
            return None
        pid = daily_status.profile_id({"stats": stats})
        if pid is not None:
            return pid
    return None


def local_upkeep_round(features, guard, *, profile=local_profile_id):
    """One round of the local database's upkeep (LOCAL_DB). With the plan tools: check the signed-in Garmin
    account (local_profile_id) against the bound one (local_db bind_account: the first one is bound, another one
    is flagged, as the history index does on a hosted server; the plan tools read only the bound account's
    plans), then finish the active plans whose race date has passed. Then each turned-on store's retention. False
    when the plan tools are on and the account could not be read (no client yet, Garmin failed, the guard refused),
    bound or not: the next round then comes sooner. A failure is one WARNING line (its type only)."""
    import local_db as ldb

    path, checked = local_db(features), True
    try:
        if plan_tools_wanted(features):
            plans = ldb.store("plan", path)
            pid = profile(guard)
            if pid is not None:
                plans.bind_account(pid)  # another account than the bound one: flagged, nothing overwritten
            checked = pid is not None
            plans.finish_past(_local_today())
            plans.retention()
        if checkin_wanted(features):
            ldb.store("checkin", path).retention()
        if analysis_wanted(features):
            import workout_copies

            analyses = ldb.store("analysis", path)
            analyses.retention()
            workout_copies.retention_beside(analyses)
    except Exception as exc:  # noqa: BLE001 - nothing may stop the server
        log.warning(LOCAL_UPKEEP_FAILED, _label(exc))
    return checked


def _wait_for_client(client, stop, wait_s):
    """Until client() gives upstream's Garmin client, at most wait_s seconds, or until `stop` is set."""
    deadline = time.monotonic() + wait_s
    while client() is None and time.monotonic() < deadline:
        if stop.wait(LOCAL_CLIENT_POLL_S):
            return


def start_local_upkeep(features, guard_fn, *, stop=None, client=None, wait_s=LOCAL_CLIENT_WAIT_S):
    """LOCAL_DB in the app: local_upkeep_round() in a daemon thread at startup, then every LOCAL_UPKEEP_S (every
    LOCAL_BIND_WAIT_S while the account could not be read), so the server starts at once. With the plan tools the
    first round waits (up to wait_s) for upstream's Garmin client, which upstream's main() makes after this thread
    starts. guard_fn gives the call guard; client (tests) finds the Garmin client. `stop` (a threading.Event,
    tests) ends the loop."""
    stop = stop or threading.Event()
    client = client or _local_garmin_client

    def run():
        if plan_tools_wanted(features):
            _wait_for_client(client, stop, wait_s)
        while True:
            checked = local_upkeep_round(features, guard_fn())
            if stop.wait(LOCAL_UPKEEP_S if checked else LOCAL_BIND_WAIT_S):
                return

    thread = threading.Thread(target=run, name="local-db-upkeep", daemon=True)
    thread.start()
    return thread


def run_role(features):
    """ROLE=worker or enqueue: run worker.main() or enqueue.main() instead of the server; its exit code."""
    name = "worker" if features.role == "worker" else "enqueue"
    try:
        module = importlib.import_module(name)
    except Exception as exc:  # noqa: BLE001
        print(
            f"launch: ROLE={features.role} cannot start: {name}.py could not be imported "
            f"({type(exc).__name__}); build the image with HISTORY=1",
            file=sys.stderr,
        )
        return 1
    setup_logging = getattr(module, "configure_logging", None)
    if callable(setup_logging):
        setup_logging()  # as when worker.py / enqueue.py run as a script: the library records hidden
    code = module.main()
    return code if isinstance(code, int) else 0


def app_garmin_client():
    """The app's logged-in garminconnect Client behind courses.garmin_client (upstream's _GarminProxy around
    the pending-login holder around garminconnect.Garmin), or None while login is pending or failed. Walks
    the wrappers through their instance dicts, so it never blocks on the login wait in __getattr__."""
    try:
        from garmin_mcp import courses
    except Exception:  # noqa: BLE001
        return None
    obj = getattr(courses, "garmin_client", None)
    for _ in range(5):
        if obj is None:
            return None
        if callable(getattr(type(obj), "_token_expires_soon", None)) and callable(
            getattr(type(obj), "_refresh_session", None)
        ):
            return obj
        inner = vars(obj) if hasattr(obj, "__dict__") else {}
        obj = inner.get("_client", inner.get("client"))
    return None


WALK_ERROR = (
    "launch: {walk} no longer reaches garminconnect's own client through upstream's _GarminProxy and "
    "_PendingGarminClient (an attribute they keep the next object in was renamed); update the walk"
)


def check_client_walks():
    """Raise RuntimeError unless app_garmin_client() and plan_writes.raw_client() still find garminconnect's own
    client behind upstream's real wrappers: the walks read the wrappers' instance dicts by name, so a renamed
    attribute would only show as a token refresh that never runs, or a plan write sent through the proxy.
    launch.patch() calls it at build time and at start. No login, no request."""
    import garmin_mcp
    from garmin_mcp import courses
    from garminconnect import Garmin

    import plan_writes

    garmin = Garmin()
    pending = garmin_mcp._PendingGarminClient(1)
    if "_client" not in vars(pending):  # where its login thread stores the client
        raise RuntimeError(WALK_ERROR.format(walk="The walk from _PendingGarminClient"))
    pending._client = garmin
    pending._ready.set()
    proxy = garmin_mcp._GarminProxy(pending, timeout=1)
    if plan_writes.raw_client(proxy) is not garmin.client:
        raise RuntimeError(WALK_ERROR.format(walk="plan_writes.raw_client()"))
    before = getattr(courses, "garmin_client", None)
    courses.garmin_client = proxy
    try:
        found = app_garmin_client()
    finally:
        courses.garmin_client = before
    if found is not garmin.client:
        raise RuntimeError(WALK_ERROR.format(walk="feature_startup.app_garmin_client()"))


def start_token_publisher(features, environ, refresh):
    """Full mode with history search on: the worker cannot read this service's /data volume, so the app
    copies its Garmin token file to Postgres, sealed with HISTORY_TOKEN_KEY, whenever it changes
    (worker_garmin.TokenPublisher, every few minutes in a daemon thread, with `refresh` as its refresh hook).
    The app stays the only one that refreshes the login. A failure is one WARNING line; the worker then waits
    ("token_stale")."""
    try:
        import worker_garmin

        store = worker_garmin.PgTokenStore(features.database_url, features.history_token_key)
        publisher = worker_garmin.TokenPublisher(
            store, (environ.get("GARMINTOKENS") or "/data/tokens").strip(), refresh=refresh
        )

        def run():
            try:
                store.migrate()
            except Exception as exc:  # noqa: BLE001
                log.warning("history token publish: the table could not be created (%s)", type(exc).__name__)
            publisher.start()

        threading.Thread(target=run, name="history-token-setup", daemon=True).start()
        return publisher
    except Exception as exc:  # noqa: BLE001
        log.warning("history token publish: could not start (%s)", type(exc).__name__)
        return None


TOKEN_CLEANUP_HISTORY_OFF = "history search is off"
TOKEN_CLEANUP_KEY_MODE = "history search runs in key mode"
TOKEN_CLEANUP_NO_DRIVER = (
    "history search is off: a Garmin token stored by an earlier full-mode history setup "
    "could not be checked or deleted, because this image has no database driver (psycopg); "
    "build it with HISTORY=1 once, or delete the history.garmin_token table by hand"
)


def start_token_cleanup(features, reason=TOKEN_CLEANUP_HISTORY_OFF, *, has_module=has_module):
    """The app started with HISTORY_SEARCH off (or on in key mode) and DATABASE_URL set: delete the sealed
    Garmin token a full-mode history setup left in Postgres (worker_garmin.delete_stored_token, which never
    raises), in a daemon thread so the server starts at once. One fixed WARNING line when a row was deleted
    ("<reason>: the stored Garmin token was deleted from the database"). An image without the database driver
    (`has_module("psycopg")` false) logs one fixed WARNING line (TOKEN_CLEANUP_NO_DRIVER); a build whose
    worker_garmin has no delete_stored_token skips it without a word."""
    if not has_module("psycopg"):
        log.warning("%s", TOKEN_CLEANUP_NO_DRIVER)
        return None
    try:
        import worker_garmin
    except Exception:  # noqa: BLE001 - not in this image
        return None
    delete = getattr(worker_garmin, "delete_stored_token", None)
    if not callable(delete):
        return None
    dsn = features.database_url

    def run():
        try:
            if delete(dsn):
                log.warning("%s: the stored Garmin token was deleted from the database", reason)
        except Exception:  # noqa: BLE001 - it never raises; nothing may stop the server
            pass

    thread = threading.Thread(target=run, name="history-token-cleanup", daemon=True)
    thread.start()
    return thread
