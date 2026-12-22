"""The history worker (ROLE=worker): claims jobs from the queue and runs their handlers.

Handlers are registered by the modules that own each kind (history_jobs: index_day, build_week, sweep, rebuild;
history_retrieval: embed_doc; analysis_jobs with ANALYSIS_STORE=on) with register(kind, handler, garmin=True|False, prepare=None). A handler is
handler(job, ctx): ctx carries the store, the queue, the guard, the Garmin client, telemetry, the worker id and
`conn`, the open transaction the job's own writes and follow-up jobs must use (queue.enqueue(..., conn=ctx.conn):
the outbox). The worker then completes the job in that same transaction, so a crash leaves either everything or
nothing. A kind that calls Garmin registers a prepare(job, ctx) step too: the worker runs it first, with no
transaction open (ctx.conn is None), and passes what it returns as ctx.prepared, so no database transaction
stays open while a Garmin call waits for the guard.

What a handler may raise, and what happens to the job:
- jobqueue.Defer(seconds, group): back to the queue after `seconds`, no attempt used (a week whose days are not
  final, a stored token that is stale: that one also logs a WARNING once the token has been stale STALE_GRACE_S,
  at most once every STALE_LOG_S);
- garmin_guard.GuardBlocked(group, until): back to the queue until `until`; rate_limited and login use no attempt
  (they wait for the shared cooldown), neither do the guard's other groups; the worker then claims only kinds
  registered with garmin=False until `until` (at most MAX_PAUSE_S);
- Permanent(group): `failed` at once (dead letter);
- anything else: grouped by tool_errors.classify_exception; bad_input and no_data are not retried, every other
  group is retried with backoff until max_attempts, then `failed`.
The log line for a failed job names the kind, the job id, the group and the exception class, never its text.

Leases: a heartbeat thread renews the claim every HEARTBEAT_S; when a renewal finds the job taken (the lease ran
out and the reaper requeued it), ctx.lost is set and the worker drops the job's transaction. Every worker reaps
expired leases every REAP_S. Stop: SIGTERM or SIGINT lets the running job finish, then the loop exits.

A stuck handler: a thread busy for MAX_BUSY_S loses its job (ctx.lost, no more renewals: the claim token fences it),
and a thread cannot be killed, so supervise() lets the other threads finish their jobs and main() ends the process
with EXIT_STUCK for the platform to restart. The reaper gives the job back with one attempt used, so a job that hangs
every time ends `failed` after jobqueue.MAX_ATTEMPTS.

Distributed tracing: each job runs inside telemetry.span("history.job", ...) linked to the traceparent stored at
enqueue time; queue wait goes in coach.queue.wait_s.

main() is the service's entry point; it needs feature_config (ROLE=worker, HISTORY_SEARCH=on, DATABASE_URL).
"""

from __future__ import annotations

import contextlib
import dataclasses
import importlib
import inspect
import logging
import os
import secrets
import signal
import sys
import threading
import time
from typing import Any, Callable, Optional

import jobqueue
import tool_errors

log = logging.getLogger("garmin_ext.worker")

POLL_S = 2.0
MAX_POLL_S = 30.0
REAP_S = 60.0
MAX_PAUSE_S = 900.0
# A job a rate-limit or login cooldown blocked is parked at most this long, then claimed again (the guard blocks it
# again while the cooldown lasts): a cooldown cleared early (the owner signed in again) frees it within the hour.
PARK_MAX_S = 3600.0
# How long one pass of the loop (reap, claim, one job) may take. No kind needs a longer limit than another: the
# backfills are chains of short jobs, never one long one. The longest a healthy job can take:
#   index_day, analysis_scan   about 35 min: 5 or 6 Garmin calls, each up to worker_garmin.INLINE_WAIT_TOTAL_S (5 min)
#                              waiting for the call guard, then the call itself (timeout 15 to 30 s)
#   analysis_one, build_week   less: up to 4 calls, or 1, and a FIT file's 45 s
#   embed_doc                  seconds; the first one downloads the 34 MB model (an hour at 10 KB/s)
#   sweep, rebuild, analysis_* database only, each statement at most 30 s (the sweep's VACUUM has no limit)
# In practice a job takes seconds. Twice the worst case: a slow job must never be taken for a stuck one.
MAX_BUSY_S = 2 * 3600.0
EXIT_STUCK = 1  # not 0: Railway's default restart policy restarts a service only after a failure
EXIT_FLUSH_S = 10.0  # tracing's last flush before a stuck worker's process ends
NOT_RETRIED = frozenset({tool_errors.BAD_INPUT, tool_errors.NO_DATA})
TOKEN_STALE = "token_stale"  # worker_garmin.TOKEN_STALE: jobs wait for the app's Garmin token
STALE_LOG_S = 3600.0  # the token_stale WARNING at most this often
# ...and only once the token has been stale this long: in the last minutes before each expiry the worker calls the
# token stale before the app's publisher (every 5 minutes) has stored a new one, in normal operation.
STALE_GRACE_S = 900.0
# Modules that may register job handlers; each one that exists and has register_jobs(register) is called.
HANDLER_MODULES = (
    "history_jobs",
    "history_extract",
    "history_docs",
    "history_store",
    "history_embed",
    "history_retrieval",
    "analysis_jobs",
)


class Permanent(Exception):
    """Raised by a handler: this job can never succeed; mark it failed now (`group` is a fixed name)."""

    def __init__(self, group: str = "internal"):
        super().__init__(group)
        self.group = group


@dataclasses.dataclass(frozen=True)
class Handler:
    fn: Callable[[Any, Any], Any]
    garmin: bool
    prepare: Optional[Callable[[Any, Any], Any]] = None


_HANDLERS: dict = {}
_LOCK = threading.Lock()
# When the token_stale WARNING was last logged, and since when the token is stale (all worker threads; a
# Garmin job that completes ends the stale spell).
_STALE_LOGGED: dict[str, Optional[float]] = {"at": None, "since": None}


def register(kind: str, handler: Callable, *, garmin: bool = True, prepare: Optional[Callable] = None) -> None:
    """Run `handler(job, ctx)` for jobs of `kind`. garmin=False marks kinds that never call Garmin (embed_doc,
    rebuild): they keep running while the guard pauses Garmin work. prepare(job, ctx), when given, runs first
    with no transaction open (the Garmin calls); its return value is ctx.prepared for the handler."""
    if not isinstance(kind, str) or not jobqueue.KIND_RE.fullmatch(kind):
        raise ValueError("worker.register: kind must match [a-z_]{1,32}")
    if not callable(handler):
        raise TypeError("worker.register: handler must be callable")
    if prepare is not None and not callable(prepare):
        raise TypeError("worker.register: prepare must be callable")
    with _LOCK:
        _HANDLERS[kind] = Handler(handler, bool(garmin), prepare)


def registered() -> dict:
    with _LOCK:
        return dict(_HANDLERS)


def clear() -> None:
    """Tests only."""
    with _LOCK:
        _HANDLERS.clear()
        _STALE_LOGGED["at"] = _STALE_LOGGED["since"] = None


@dataclasses.dataclass
class Context:
    store: Any
    queue: Any
    guard: Any
    garmin: Any
    telemetry: Any
    worker_id: str
    job: Any = None
    conn: Any = None
    vectors: Any = None  # a LangChain VectorStore, when the worker has one (sweep's retention deletes)
    prepared: Any = None  # what the kind's prepare step returned (its Garmin answers)
    lost: threading.Event = dataclasses.field(default_factory=threading.Event)


# --- telemetry, never in the way ----------------------------------------------------------------------------------


def _span_accepts(fn, name) -> bool:
    try:
        return name in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


# The worker's outcome -> coach.job.status (telemetry's allowed values).
_SPAN_STATUS = {jobqueue.DONE: "done", jobqueue.FAILED: "failed"}


@contextlib.contextmanager
def job_span(telemetry, job):
    """telemetry.span("history.job", ...) as a child of the traceparent stored at enqueue time (a span link when
    the telemetry module takes links but no parent); a null context when telemetry is off, missing or fails.
    Yields the span (or None)."""
    span_fn = getattr(telemetry, "span", None) if telemetry is not None else None
    if not callable(span_fn):
        yield None
        return
    attrs = {
        "coach.job.kind": job.kind,
        "coach.job.attempt": job.attempts + 1,
        "coach.queue.wait_s": round(job.wait_s, 3),
    }
    kwargs = {}
    try:
        if job.traceparent:
            if _span_accepts(span_fn, "parent"):
                kwargs["parent"] = job.traceparent
            else:
                extract = getattr(telemetry, "extract_link", None)
                link = extract(job.traceparent) if callable(extract) else None
                if link is not None and _span_accepts(span_fn, "links"):
                    kwargs["links"] = [link]
        cm = span_fn("history.job", attrs, **kwargs)
        span = cm.__enter__()
    except Exception as exc:  # noqa: BLE001 - tracing never stops a job
        log.debug("worker: span not started (%s)", type(exc).__name__)
        yield None
        return
    try:
        yield span
    except BaseException:
        with contextlib.suppress(Exception):
            cm.__exit__(*sys.exc_info())
        raise
    else:
        with contextlib.suppress(Exception):
            cm.__exit__(None, None, None)


def _set_status(span, outcome: str, group: Optional[str] = None) -> None:
    if span is None:
        return
    with contextlib.suppress(Exception):
        span.set({"coach.job.status": _SPAN_STATUS.get(outcome, "retry")})
        if group and outcome != jobqueue.DONE:
            span.error(group)


def _metric(telemetry, kind: str, name: str, value, attrs: dict) -> None:
    fn = getattr(telemetry, f"metric_{kind}", None) if telemetry is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            fn(name, value, attrs=attrs)


def record_cooldown(telemetry, guard) -> None:
    """Gauge: 1 while a Garmin cooldown is on, with its group (the app sends it too, but only on a tool call; here a
    login the worker found expired shows before anyone asks a question)."""
    read = getattr(guard, "cooldown", None)
    if not callable(read):
        return
    until, group = read()
    active = until is not None and until > time.time()
    attrs = {"coach.error_group": group} if active and group in tool_errors.GROUPS else {}
    _metric(telemetry, "gauge", "coach.garmin.cooldown.active", 1 if active else 0, attrs)


def record_queue_stats(telemetry, stats: dict) -> None:
    """Gauges: jobs by status and the oldest ready job's age (Grafana alerts on failed > 0 and age > 1 day)."""
    for status in jobqueue.STATUSES:
        _metric(telemetry, "gauge", "coach.queue.depth", stats.get(status, 0), {"coach.job.status": status})
    _metric(telemetry, "gauge", "coach.queue.oldest_age", stats.get("oldest_ready_age_s") or 0.0, {})


# --- the loop -------------------------------------------------------------------------------------------------------


def _is_guard_block(exc) -> bool:
    return type(exc).__name__ == "GuardBlocked" and hasattr(exc, "group")


def _is_permanent(exc) -> bool:
    """worker.Permanent, also when this file runs as __main__ and the handler modules imported a second copy
    of it as `worker` (then the classes differ): matched by name and its fixed `group`."""
    if isinstance(exc, Permanent):
        return True
    return any(
        cls.__name__ == "Permanent" and cls.__module__ in ("worker", "__main__") for cls in type(exc).__mro__
    ) and isinstance(getattr(exc, "group", None), str)


def _is_defer(exc) -> bool:
    """jobqueue.Defer (TokenStale too), also from a second copy of jobqueue: matched by name and `seconds`."""
    if isinstance(exc, jobqueue.Defer):
        return True
    return any(cls.__name__ == "Defer" and cls.__module__ == "jobqueue" for cls in type(exc).__mro__) and isinstance(
        getattr(exc, "seconds", None), (int, float)
    )


def new_worker_id(n: int = 0) -> str:
    return f"w-{secrets.token_hex(4)}-{n}"


class Worker:
    """One claim-run-finish loop. Several may share a queue (threads or processes)."""

    def __init__(
        self,
        queue,
        *,
        store=None,
        guard=None,
        garmin=None,
        telemetry=None,
        worker_id=None,
        handlers: Optional[dict] = None,
        clock: Callable[[], float] = time.time,
        heartbeat_s: float = jobqueue.HEARTBEAT_S,
        reap_s: float = REAP_S,
        poll_s: float = POLL_S,
        stop: Optional[threading.Event] = None,
        vectors=None,
        max_busy_s: float = MAX_BUSY_S,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self.queue = queue
        self.vectors = vectors
        self.store, self.guard, self.garmin, self.telemetry = store, guard, garmin, telemetry
        self.worker_id = worker_id or new_worker_id()
        self._handlers = handlers
        self._clock = clock
        self._heartbeat_s = heartbeat_s
        self._reap_s = reap_s
        self._poll_s = poll_s
        self._last_reap: Optional[float] = None
        self._max_busy_s = max_busy_s
        self._monotonic = monotonic  # not the wall clock: a clock change or a laptop's sleep is not run time
        # (since when, the job's Context or None) while run_once runs; replaced whole, so other threads read a pair.
        self._busy: Optional[tuple] = None
        self.garmin_paused_until = 0.0
        self.stop_event = stop or threading.Event()
        self.outcomes: list = []  # (job id, kind, outcome) for tests and logs

    def handlers(self) -> dict:
        return dict(self._handlers) if self._handlers is not None else registered()

    def stop(self) -> None:
        self.stop_event.set()

    def _kinds(self, handlers: dict) -> list:
        if self._clock() < self.garmin_paused_until:
            return sorted(k for k, h in handlers.items() if not h.garmin)
        return sorted(handlers)

    def maybe_reap(self) -> None:
        now = self._clock()
        if self._last_reap is not None and now - self._last_reap < self._reap_s:
            return
        self._last_reap = now
        try:
            out = self.queue.reap()
        except Exception as exc:  # noqa: BLE001
            log.warning("worker: reap failed (%s)", type(exc).__name__)
            return
        if out.get("requeued") or out.get("failed"):
            log.info("worker: reaped expired leases: requeued %d, failed %d", out["requeued"], out["failed"])
        if self.telemetry is not None:
            try:
                record_queue_stats(self.telemetry, self.queue.stats())
                record_cooldown(self.telemetry, self.guard)
            except Exception as exc:  # noqa: BLE001
                log.debug("worker: queue stats failed (%s)", type(exc).__name__)

    def overrun(self) -> Optional[tuple]:
        """(job kind or None, seconds) once this pass has run MAX_BUSY_S, else None. The job is then lost: its lease
        is not renewed again and nothing it still does is kept. Any thread may ask."""
        busy = self._busy
        if busy is None:
            return None
        since, ctx = busy
        age = self._monotonic() - since
        if age < self._max_busy_s:
            return None
        if ctx is not None:
            ctx.lost.set()
        return (ctx.job.kind if ctx is not None else None), age

    def _heartbeat(self, job, ctx, done: threading.Event) -> None:
        while not done.wait(self._heartbeat_s):
            if self.overrun() is not None or ctx.lost.is_set():
                return
            try:
                ok = self.queue.heartbeat(job)
            except Exception as exc:  # noqa: BLE001 - try again next beat; the lease covers 5 beats
                log.warning("worker: heartbeat failed (%s)", type(exc).__name__)
                continue
            if not ok:
                ctx.lost.set()
                return

    def run_once(self) -> bool:
        """Reap if due, claim one job and run it. False when there was nothing to do."""
        since = self._monotonic()
        self._busy = (since, None)
        try:
            return self._run_next(since)
        finally:
            self._busy = None

    def _run_next(self, since: float) -> bool:
        self.maybe_reap()
        handlers = self.handlers()
        kinds = self._kinds(handlers)
        if not kinds:
            return False
        job = self.queue.claim(self.worker_id, kinds)
        if job is None:
            return False
        handler = handlers.get(job.kind)
        if handler is None:  # registered when claimed, removed since: someone else's job
            self.queue.defer(job, 60.0, "internal")
            return True
        ctx = Context(
            store=self.store,
            queue=self.queue,
            guard=self.guard,
            garmin=self.garmin,
            telemetry=self.telemetry,
            worker_id=self.worker_id,
            job=job,
            vectors=self.vectors,
        )
        self._busy = (since, ctx)
        bind = getattr(self.garmin, "for_job", None) if self.garmin is not None else None
        if callable(bind):
            # This job's client: its short guard waits stop when the job loses its lease or the worker stops.
            ctx.garmin = bind(lost=ctx.lost, stop=self.stop_event)
        done = threading.Event()
        beat = None
        if self._heartbeat_s and self._heartbeat_s > 0:
            beat = threading.Thread(
                target=self._heartbeat, args=(job, ctx, done), daemon=True, name=f"heartbeat-{job.id}"
            )
            beat.start()
        try:
            with job_span(self.telemetry, job) as span:
                outcome, group = self._run(job, handler, ctx)
                _set_status(span, outcome, group)
        finally:
            done.set()
            if beat is not None:
                beat.join(timeout=5)
        self.outcomes.append((job.id, job.kind, outcome))
        _metric(
            self.telemetry,
            "count",
            "coach.jobs",
            1,
            {"coach.job.kind": job.kind, "coach.job.status": _SPAN_STATUS.get(outcome, "retry")},
        )
        _metric(self.telemetry, "observe", "coach.queue.wait", round(job.wait_s, 3), {"coach.job.kind": job.kind})
        return True

    def _run(self, job, handler: Handler, ctx: Context) -> tuple:
        try:
            if handler.prepare is not None:
                # The Garmin calls, before any transaction: a guard wait never holds a connection or a lock.
                ctx.prepared = handler.prepare(job, ctx)
                if ctx.lost.is_set():
                    raise jobqueue.LeaseLost()
            with self.queue.transaction() as conn:
                ctx.conn = conn
                handler.fn(job, ctx)
                if ctx.lost.is_set():
                    raise jobqueue.LeaseLost()
                self.queue.complete(job, conn=conn)
            if handler.garmin:
                with _LOCK:
                    _STALE_LOGGED["since"] = None
            return jobqueue.DONE, None
        except jobqueue.LeaseLost:
            log.info("worker: job %s (%s) lost its lease; its changes were rolled back", job.id, job.kind)
            return "lost", None
        except Exception as exc:  # noqa: BLE001 - every failure is grouped, the text is never logged
            if _is_defer(exc):
                group = getattr(exc, "group", None)
                # _is_defer and _is_permanent check the class: its attributes are there.
                self.queue.defer(job, exc.seconds, group)  # type: ignore[attr-defined]
                if group == TOKEN_STALE:
                    self._log_stale(exc.seconds)  # type: ignore[attr-defined]
                return "deferred", group
            if _is_permanent(exc):
                group = jobqueue.clean_group(exc.group)  # type: ignore[attr-defined]
                self.queue.fail(job, group, retryable=False)
                log.warning("worker: job %s (%s) failed for good: group=%s", job.id, job.kind, group)
                return jobqueue.FAILED, group
            if _is_guard_block(exc):
                return self._blocked(job, exc)
            group = tool_errors.classify_exception(exc)[0]
            status = self.queue.fail(job, group, retryable=group not in NOT_RETRIED)
            level = logging.WARNING if status == jobqueue.FAILED else logging.INFO
            log.log(
                level,
                "worker: job %s (%s) attempt %d failed: group=%s type=%s -> %s",
                job.id,
                job.kind,
                job.attempts + 1,
                group,
                type(exc).__name__,
                status,
            )
            return status or "lost", group

    def _log_stale(self, seconds: float) -> None:
        """One WARNING at most every STALE_LOG_S (across worker threads) while jobs wait for the Garmin token, once
        it has been stale for STALE_GRACE_S (review 1.4.1 C14: before that it is the normal refresh gap; INFO)."""
        now = self._clock()
        with _LOCK:
            since = _STALE_LOGGED["since"]
            if since is None or now < since:
                since = _STALE_LOGGED["since"] = now
            last = _STALE_LOGGED["at"]
            quiet = now - since < STALE_GRACE_S or (last is not None and 0 <= now - last < STALE_LOG_S)
            if not quiet:
                _STALE_LOGGED["at"] = now
        if quiet:
            log.info("worker: Garmin jobs wait %.0f s for a fresh Garmin token from the app", seconds)
            return
        log.warning(
            "worker: Garmin jobs wait %.0f s: no usable Garmin token from the app (group=%s). Check "
            "that the app runs with HISTORY_SEARCH=on, the same HISTORY_TOKEN_KEY and a working Garmin "
            "login",
            seconds,
            TOKEN_STALE,
        )

    def _blocked(self, job, exc) -> tuple:
        group = jobqueue.clean_group(getattr(exc, "group", None))
        until = getattr(exc, "until", None)
        now = self._clock()
        try:
            until = float(until) if until is not None else None
        except (TypeError, ValueError):
            until = None
        wait_until = until if until is not None and until > now else now + 60.0
        self.garmin_paused_until = min(wait_until, now + MAX_PAUSE_S)
        if group in jobqueue.NOT_ATTEMPTS:
            self.queue.fail(job, group, retryable=True, until=min(wait_until, now + PARK_MAX_S))
        else:
            self.queue.defer(job, wait_until - now, group)
        return "blocked", group

    def run(self) -> None:
        """Until stop(): run jobs back to back; when idle, poll with a growing pause (POLL_S up to MAX_POLL_S)."""
        idle = self._poll_s
        while not self.stop_event.is_set():
            try:
                worked = self.run_once()
            except Exception as exc:  # noqa: BLE001 - a database blip: wait and try again
                log.warning("worker: loop error (%s)", type(exc).__name__)
                worked = False
            if worked:
                idle = self._poll_s
                continue
            self.stop_event.wait(idle)
            idle = min(idle * 2, MAX_POLL_S)


def supervise(workers: list, threads: list, stop: threading.Event) -> bool:
    """Wait until every worker thread has ended. A thread stuck past MAX_BUSY_S cannot be ended: one log line, the
    others stop claiming and finish the job they run (each within its own MAX_BUSY_S), and the answer is False: the
    process must end. False too when the stuck thread came back meanwhile (the worker has stopped by then)."""
    stuck: set = set()
    while True:
        for i, (worker_, thread) in enumerate(zip(workers, threads)):
            thread.join(timeout=1.0)
            over = worker_.overrun() if thread.is_alive() and i not in stuck else None
            if over is not None:
                stuck.add(i)
                log.error(
                    "worker: stuck for %d min (%s): the job is given up and the worker restarts",
                    over[1] // 60,
                    f"{over[0]} job" if over[0] else "no job, a database call",
                )
                stop.set()
        if all(i in stuck for i, thread in enumerate(threads) if thread.is_alive()):
            return not stuck


# --- the service ------------------------------------------------------------------------------------------------------


def load_handlers(modules=HANDLER_MODULES) -> list:
    """Import each handler module that exists and call its register_jobs(register). Returns the names loaded."""
    loaded = []
    for name in modules:
        try:
            mod = importlib.import_module(name)
        except ModuleNotFoundError as exc:
            if exc.name == name:
                continue
            raise
        hook = getattr(mod, "register_jobs", None)
        if callable(hook):
            hook(register)
            loaded.append(name)
    return loaded


def _build_guard(shared):
    import garmin_guard

    cls = garmin_guard.GarminGuard
    try:
        return cls(shared=shared)
    except TypeError:
        return cls(shared)


def _setup_telemetry(cfg):
    """The telemetry module when TRACING is on and its setup worked, else None (then nothing calls it)."""
    if not getattr(cfg, "tracing", False):
        return None
    try:
        import telemetry
    except ModuleNotFoundError:
        return None
    try:
        telemetry.setup(cfg)
    except Exception as exc:  # noqa: BLE001
        log.warning("worker: tracing setup failed (%s); running without it", type(exc).__name__)
        return None
    return telemetry


def main(argv=None, environ=None) -> int:
    environ = os.environ if environ is None else environ
    import feature_config
    import status_common

    problems = feature_config.problems(environ)
    for line in problems:
        print(f"worker: config error: {line}", file=sys.stderr)
    if problems:
        return 1
    cfg = feature_config.load(environ)
    if cfg.role != "worker" or not cfg.history:
        print("worker: config error: the worker runs only with ROLE=worker and HISTORY_SEARCH=on", file=sys.stderr)
        return 1
    if cfg.history_forget:
        # The app deletes the history at its startup; a worker must not recreate the tables meanwhile.
        log.warning("worker: HISTORY_FORGET=yes: idle until the flag is removed (the app deletes the history)")
        idle = threading.Event()
        signal.signal(signal.SIGTERM, lambda signum, frame: idle.set())
        idle.wait()
        return 0
    n = cfg.worker_concurrency
    try:
        tz = status_common.zone()
    except ValueError as exc:
        print(f"worker: config error: {exc}", file=sys.stderr)
        return 1
    dsn = cfg.database_url or environ.get("DATABASE_URL", "")
    # As launch._setup_features: every secret form registered for redaction, tracing set up (it reads the
    # OTLP headers), then the secret variables taken out of the environment.
    for value in feature_config.secret_values(cfg):
        tool_errors.register_secret(value)
    tool_errors.register_secret(dsn)
    tele = _setup_telemetry(cfg)
    feature_config.take_secrets(environ)

    import garmin_guard_pg
    import history_store
    import worker_garmin

    # The store's migrations first (its versioned files), then the queue's, the guard's and the token's
    # tables; all take the one advisory lock (jobqueue.MIGRATE_LOCK_ID), all in schema history.
    # A failure here (the database is not up yet, a migration fails) ends the worker with one fixed line and
    # exit status 1, as enqueue does: never a raw traceback outside the redacting log handler, and telemetry
    # is shut down. The platform restarts the worker.
    try:
        store = history_store.PgHistoryStore(dsn)
        store.migrate()
        queue = jobqueue.PgJobQueue(dsn)
        queue.migrate()
        shared = garmin_guard_pg.PgSharedState(dsn, tz)
        shared.migrate()
        guard = _build_guard(shared)
    except Exception as exc:  # noqa: BLE001 - a fixed line and exit 1; the restart tries again
        _startup_failed(exc)
        _shutdown(tele)
        return 1
    try:
        token_store = None
        if cfg.garmin_auth == "full":
            key = cfg.history_token_key
            if key is None:
                raise ValueError(worker_garmin.ERR_TOKEN_KEY)
            token_store = worker_garmin.PgTokenStore(dsn, key)
            token_store.migrate()
        garmin = worker_garmin.build(environ, guard, dsn=dsn, token_store=token_store)
    except ValueError as exc:
        print(f"worker: config error: {exc}", file=sys.stderr)
        _shutdown(tele)
        return 1
    except Exception as exc:  # noqa: BLE001 - the token table's migration or the Garmin client: as above
        _startup_failed(exc)
        _shutdown(tele)
        return 1
    vectors = None
    try:
        import history_retrieval

        vectors = history_retrieval.worker_vectors(dsn)  # deletes vector rows by id; no model needed
    except Exception as exc:  # noqa: BLE001 - the sweep then skips vector deletes (history_jobs logs it)
        log.warning("worker: no vector store for retention deletes (%s)", type(exc).__name__)
    loaded = load_handlers()
    kinds = sorted(registered())
    log.info(
        "worker: on, %d thread(s), handlers from %s, kinds %s", n, ",".join(loaded) or "none", ",".join(kinds) or "none"
    )
    if not kinds:
        print("worker: config error: no job handlers are registered", file=sys.stderr)
        _shutdown(tele)
        return 1

    stop = threading.Event()

    def on_signal(signum, frame):
        log.info("worker: stop requested; finishing the running job")
        stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    workers = [
        Worker(
            queue,
            store=store,
            guard=guard,
            garmin=garmin,
            telemetry=tele,
            worker_id=new_worker_id(i),
            stop=stop,
            vectors=vectors,
        )
        for i in range(n)
    ]
    threads = [threading.Thread(target=w.run, name=f"worker-{i}") for i, w in enumerate(workers)]
    for t in threads:
        t.start()
    if not supervise(workers, threads, stop):
        _end_process(tele)
    _shutdown(tele)
    log.info("worker: stopped")
    return 0


def _startup_failed(exc: BaseException) -> None:
    """The one log line for a start-up that failed: the error class, and for a database error its SQLSTATE and
    driver class (StoreError.label()). Never the message: it can hold the database host."""
    label = getattr(exc, "label", None)
    what = label() if callable(label) else type(exc).__name__
    log.error(
        "worker: start-up failed (%s): the database did not answer or a migration failed; "
        "the worker exits with status 1",
        what,
    )


def _shutdown(tele) -> None:
    if tele is not None:
        with contextlib.suppress(Exception):
            tele.shutdown()


def _end_process(tele) -> None:
    """End the process with EXIT_STUCK although a thread hangs: a normal exit would wait for that thread for ever.
    The database drops its connections, so an open transaction is rolled back."""
    flush = threading.Thread(target=_shutdown, args=(tele,), daemon=True, name="last-flush")
    flush.start()
    flush.join(timeout=EXIT_FLUSH_S)
    os._exit(EXIT_STUCK)


def configure_logging() -> None:
    """INFO lines on stdout, warnings and errors on stderr; the Garmin libraries' records hidden and registered secrets redacted
    (log_privacy: garminconnect logs a failed call with the display name in the path and Garmin's answer)."""
    import log_privacy

    logging.basicConfig(
        level=logging.INFO, handlers=[log_privacy.LevelStreamHandler("%(asctime)s %(levelname)s %(name)s: %(message)s")]
    )
    log_privacy.install()


if __name__ == "__main__":
    configure_logging()
    # Run the importable module, not this __main__ copy: the handler modules `import worker`, and their
    # worker.Permanent must be the class the loop catches.
    import worker as _w

    sys.exit(_w.main())
