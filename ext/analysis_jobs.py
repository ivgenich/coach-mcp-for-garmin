"""Stored activity analyses (1.4.0, ANALYSIS_STORE=on): the history worker's jobs that fill and keep the store.

worker.load_handlers() imports this module and calls register_jobs(register); with ANALYSIS_STORE=on in the
worker's environment it registers the four kinds, without it each kind completes as a no-op (switched_off: the app
with the switch on queues the sweep at its start, and no job may stay queued; the sweep is put back for up to
two hours first, so a worker whose deploy with the switch is still coming does not complete it). history_jobs.scheduled_jobs() adds
the daily analysis_sweep with the switch on, and history_jobs.sweep() deletes the rows past the history's
retention either way.

- analysis_sweep {"m", "rules"} (no Garmin; the metrics and rules versions of the build that queued it: a worker of
  an older build puts it back for up to two hours, hj.put_back, so during a deploy the old worker cannot complete
  the new app's sweep): the retention, an analysis_rederive when a stored row has another rules or
  metrics version, the scan of the last SCAN_DAYS days (new activities), the next older scan while the backfill
  has not reached BACKFILL_DAYS back (meta META_OLDEST: the oldest day a scan finished), and one older window
  the backfill has passed, a different one each day over REVISIT_WINDOWS (an analysis that failed for good is
  tried again).
- analysis_scan {"end", "chain"?}: one Garmin call per LIST_LIMIT activities (at most LIST_PAGES), the activity
  list of the SCAN_DAYS days ending `end` (never
  before the backfill's first day); an analysis_one for each run, ride or swim not stored under the current
  rules; with "chain", META_OLDEST moves to the window's first day and the next older window is queued. A list
  that failed moves nothing: the next sweep queues the same window again.
- analysis_one {"activity_id"}: Analyzer.analyze(client, id) on the worker's guarded client, then the row
  (analysis_store.make_row), in the job's transaction. An activity already stored under the current rules is not
  fetched again. A guard refusal or a Defer inside the analysis (whose fetch_all turns it into a missing source)
  reaches the worker loop as it came; another Garmin failure is retried by its group; Garmin having nothing
  (no such activity, no laps) is worker.Permanent no_data, and the activity goes on META_NOTHING so later scans
  under the same rules skip it.
- analysis_rederive {"n"?}: up to REDERIVE_BATCH rows of another rules or metrics version re-derived from their
  extract (Analyzer.derive), no Garmin call; it queues itself again while rows remain. A row whose extract the
  rules cannot read is deleted, and the next scan analyses that activity again.

Pacing: every Garmin call goes through the worker's GuardedGarmin, so garmin_guard paces it like index_day's
(one call every 5 s for all workers together, at most 300 a local day, only from 12:00 to 22:00 local, and a
pause after a rate limit or a login failure). Sharing that budget with index_day: the scan and analysis jobs are
queued at PRIORITY (below index_day's 0, so a queued index_day job is always claimed first), and they use at
most DAILY_SHARE of the 300 daily calls (meta META_BUDGET counts them per local day; an analysis reserves
CALLS_PER_ANALYSIS before it starts, the check and the write in one step under the meta row's lock, so also across
worker processes, and gives back what it did not use).
Past the share the job waits for the next window (12:00 local) without
using an attempt. Resumable and idempotent: job keys are the window end and the activity id, a stored activity
is skipped, and every write and follow-up job is in the job's own transaction.

Logs: counts and fixed texts only, never an id, a date of an activity or a value.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import re
import threading
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Set, Tuple

import analysis_store as ast
import analysis_trend as at
import history_jobs as hj
import history_store as hs
import status_common as sc
import tool_errors

LOG = logging.getLogger("garmin_ext.analysis")

SWITCH_ENV = "ANALYSIS_STORE"
KINDS = ("analysis_sweep", "analysis_scan", "analysis_one", "analysis_rederive")
# A sweep queued by a newer build waits this long on an older worker (the deploy replaces that worker).
SWEEP_NEWER_WAIT_S = 60.0
# A sweep on a worker without ANALYSIS_STORE=on waits this long (its own deploy with the switch may be coming).
SWITCH_OFF_WAIT_S = 600.0
BACKFILL_DAYS = 183  # six months
SCAN_DAYS = 14
LIST_LIMIT = 100
LIST_PAGES = 5  # a window's list is read page by page (one budget call each) up to this many pages
PRIORITY = -10
DAILY_SHARE = 150  # of garmin_guard.BUCKET_DAILY_MAX (300): index_day keeps the rest
CALLS_PER_ANALYSIS = 4
REDERIVE_BATCH = 200
META_BUDGET = "analysis_calls"  # "YYYY-MM-DD:n": the Garmin calls the analysis jobs used that local day
META_OLDEST = "analysis_scanned_from"  # the oldest day the backfill's scans finished
# "<rules version>:<id>,<id>,...": the newest activities Garmin had nothing to store for (no laps) under those rules;
# the scan skips them, so a manual activity costs no calls every day (as many ids as fit in a meta value).
META_NOTHING = "analysis_nothing"
REVISIT_WINDOWS = -(-(BACKFILL_DAYS - SCAN_DAYS) // SCAN_DAYS)  # the older windows a daily revisit cycles through
_KEY_UNSAFE = re.compile(r"[^A-Za-z0-9_:.-]")
SPORTS = frozenset(at.SPORTS)
# The daily share's check and reservation, one at a time in this process (the worker's job threads); the meta
# row's lock (_lock_budget) does the same across processes.
_BUDGET_LOCK = threading.Lock()


def switch_on(environ: Optional[Any] = None) -> bool:
    env = os.environ if environ is None else environ
    return str(env.get(SWITCH_ENV) or "").strip().lower() == "on"


def _now() -> dt.datetime:
    return hj._now()


def _today() -> dt.date:
    return _now().date()


def _store(ctx: Any) -> Any:
    store = ast.for_history_store(ctx.store)
    if store is None:
        raise hj._permanent("internal")
    return store


def _enqueue(ctx: Any, kind: str, key: str, payload: Dict[str, Any], priority: int = PRIORITY) -> None:
    ctx.queue.enqueue(kind, key, payload, traceparent=hj._traceparent(ctx), priority=priority, conn=ctx.conn)


def _first_day(today: dt.date) -> dt.date:
    return today - dt.timedelta(days=BACKFILL_DAYS)


# --- the daily call budget ------------------------------------------------------------------------------------


def budget_used(store: Any, today: dt.date, conn: Any = None) -> int:
    """The Garmin calls the analysis jobs used on `today` (META_BUDGET)."""
    raw = store.meta_get(META_BUDGET, conn=conn) or ""
    day, _sep, n = raw.partition(":")
    return int(n) if day == today.isoformat() and n.isdigit() else 0


def _lock_budget(store: Any, conn: Any) -> None:
    """The META_BUDGET row locked for this transaction (history_store.meta_lock): two worker processes never pass
    the share together (_BUDGET_LOCK holds only this process's threads)."""
    lock = getattr(store, "meta_lock", None)
    if callable(lock):
        lock(META_BUDGET, conn=conn)


def _budget_add(store: Any, day: dt.date, calls: int) -> None:
    """Add `calls` (negative: return what a reservation did not use) to `day`'s count, in its own transaction.
    Nothing when the count already belongs to a later day, or to another day for a return."""
    if calls == 0:
        return
    with _BUDGET_LOCK, store.transaction() as conn:
        _lock_budget(store, conn)
        raw = store.meta_get(META_BUDGET, conn=conn) or ""
        stored_day = raw.partition(":")[0]
        if stored_day and stored_day != day.isoformat() and (calls < 0 or stored_day > day.isoformat()):
            return
        used = budget_used(store, day, conn)
        store.meta_set(META_BUDGET, f"{day.isoformat()}:{max(0, used + calls)}", conn=conn)


def _budget_reserve(ctx: Any, calls: int) -> dt.date:
    """Reserve `calls` of today's DAILY_SHARE before a job calls Garmin; the check and the write are one step
    (a lock and one transaction), so job threads never pass the share together. jobqueue.Defer until the next
    window start when the share has no room. Returns the day the reservation counts on."""
    today = _today()
    with _BUDGET_LOCK, ctx.store.transaction() as conn:
        _lock_budget(ctx.store, conn)
        used = budget_used(ctx.store, today, conn)
        if used + calls <= DAILY_SHARE:
            ctx.store.meta_set(META_BUDGET, f"{today.isoformat()}:{used + calls}", conn=conn)
            return today
    import garmin_guard

    now = time.time()
    wait = max(60.0, garmin_guard.next_window_start(now, sc.zone()) - now)
    raise hj._defer(wait, "analysis_budget")


class _Counting:
    """ctx.garmin with a count of the calls made through it (the budget), safe across fetch_all's threads.
    Attributes pass through. It also keeps the first refusal that belongs to the worker loop (GuardBlocked, a
    jobqueue.Defer such as TokenStale: `blocked`) and the first other failure Garmin did not answer as "no data"
    (`failed`): analyze_activity's fetch_all turns both into a missing source, and the job must not."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self._lock = threading.Lock()
        self.calls = 0
        self.blocked: Optional[BaseException] = None
        self.failed: Optional[BaseException] = None

    def _note(self, exc: BaseException) -> None:
        with self._lock:
            if hj._passthrough(exc):
                self.calls -= 1  # refused before Garmin was called
                if self.blocked is None:
                    self.blocked = exc
            elif self.failed is None and tool_errors.classify_exception(exc)[0] != tool_errors.NO_DATA:
                self.failed = exc

    def __getattr__(self, name: str) -> Any:
        target = getattr(self._inner, name)
        if not callable(target):
            return target

        def call(*args: Any, **kwargs: Any) -> Any:
            with self._lock:
                self.calls += 1
            try:
                return target(*args, **kwargs)
            except Exception as exc:
                self._note(exc)
                raise

        call.__name__ = name
        return call


# --- analysis_sweep -------------------------------------------------------------------------------------------


def _rederive_key(rules: str, n: int) -> str:
    return f"analysis_rederive:{_KEY_UNSAFE.sub('-', rules)}:m{at.METRICS_VERSION}:{n}"


def _from_newer_build(payload: Any, analyzer: Optional[ast.Analyzer]) -> bool:
    """True when the sweep was queued by a build with a newer metrics or rules version than this worker's: during
    a deploy the old worker may still run for a few seconds and must not complete the new app's sweep (it would
    see no stale row and the re-derive would wait a day)."""
    if not isinstance(payload, Mapping):
        return False
    m = payload.get("m")
    if isinstance(m, int) and not isinstance(m, bool) and m > at.METRICS_VERSION:
        return True
    rules, own = payload.get("rules"), str(analyzer.rules_version) if analyzer is not None else ""
    return isinstance(rules, str) and rules.isdigit() and own.isdigit() and int(rules) > int(own)


def sweep(job: Any, ctx: Any) -> None:
    if _from_newer_build(getattr(job, "payload", None), ast.analyzer()):
        LOG.info("analysis: sweep put back: a newer build queued it")
        hj.put_back(job, SWEEP_NEWER_WAIT_S, "newer_build")  # returns once the job is too old: it ends here
        return
    store, conn = ctx.store, ctx.conn
    astore = _store(ctx)
    astore.retention(_today())  # every account's, also while another account is signed in
    if store.meta_get(hs.META_MISMATCH, conn=conn) == "yes":
        LOG.info("analysis: sweep queued nothing: the Garmin account changed")
        return
    fp = store.meta_get(hs.META_ACCOUNT, conn=conn)
    analyzer = ast.analyzer()
    if not fp or analyzer is None:
        LOG.info("analysis: sweep queued nothing (%s)", "no account yet" if not fp else "no analyzer in this build")
        return
    today = _today()
    queued = 0
    if astore.stale(fp, analyzer.rules_version, at.METRICS_VERSION, 1, conn=conn):
        _enqueue(ctx, "analysis_rederive", _rederive_key(analyzer.rules_version, 0), {"n": 0}, priority=0)
        queued += 1
    _enqueue(ctx, "analysis_scan", f"analysis_scan:{today.isoformat()}", {"end": today.isoformat()})
    queued += 1
    oldest = _oldest(store, conn)
    first = _first_day(today)
    if oldest is None:
        older = today - dt.timedelta(days=SCAN_DAYS)
    elif oldest > first:
        older = oldest - dt.timedelta(days=1)
    else:
        older = None
    if older is not None and older >= first:
        _enqueue(ctx, "analysis_scan", f"analysis_scan:{older.isoformat()}", {"end": older.isoformat(), "chain": True})
        queued += 1
    again = _revisit_end(today, oldest)
    if again is not None:
        _enqueue(ctx, "analysis_scan", f"analysis_scan:{again.isoformat()}", {"end": again.isoformat()})
        queued += 1
    LOG.info("analysis: sweep queued %d job(s)", queued)


def _revisit_end(today: dt.date, oldest: Optional[dt.date]) -> Optional[dt.date]:
    """The end of the one older window the daily sweep lists again, in turn over REVISIT_WINDOWS days, so an
    activity whose analysis failed for good once (Garmin down for hours) is tried again within about two weeks.
    None while the backfill has not passed that window yet (its chain lists it)."""
    end = today - dt.timedelta(days=SCAN_DAYS * (1 + today.toordinal() % REVISIT_WINDOWS))
    if oldest is None or end < oldest or end < _first_day(today):
        return None
    return end


def _oldest(store: Any, conn: Any) -> Optional[dt.date]:
    raw = store.meta_get(META_OLDEST, conn=conn)
    try:
        return dt.date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


# --- activities with nothing to store --------------------------------------------------------------------------


def nothing_to_store(store: Any, rules: str, conn: Any = None) -> Set[int]:
    """The activity ids META_NOTHING holds for `rules` (another rules version's list counts for nothing)."""
    raw = store.meta_get(META_NOTHING, conn=conn) or ""
    version, sep, ids = raw.partition(":")
    if not sep or version != str(rules):
        return set()
    return {int(i) for i in ids.split(",") if i.isdigit()}


def _mark_nothing(store: Any, rules: str, activity_id: int) -> None:
    """Add `activity_id` to META_NOTHING under `rules`, newest first, dropping the oldest ids that no longer fit;
    in its own transaction (the job fails for good after this). A failure is one log line."""
    try:
        with store.transaction() as conn:
            raw = store.meta_get(META_NOTHING, conn=conn) or ""
            version, sep, old = raw.partition(":")
            ids = [str(activity_id)] + [i for i in old.split(",") if i.isdigit() and i != str(activity_id)]
            if not sep or version != str(rules):
                ids = ids[:1]
            value = f"{rules}:"
            for i in ids:
                if len(value) + len(i) + 1 > hs.META_VALUE_MAX:
                    break
                value += ("," if not value.endswith(":") else "") + i
            store.meta_set(META_NOTHING, value, conn=conn)
    except Exception as exc:  # noqa: BLE001 - the mark only saves calls
        LOG.info("analysis: an activity with nothing to store was not marked (%s)", type(exc).__name__)


# --- analysis_scan --------------------------------------------------------------------------------------------


def _window(job: Any, today: dt.date) -> Tuple[dt.date, dt.date]:
    end = hj._date((job.payload or {}).get("end"))
    if end > today:
        raise hj._permanent(tool_errors.BAD_INPUT)
    start = max(end - dt.timedelta(days=SCAN_DAYS - 1), _first_day(today))
    return start, end


def _list_page(job: Any, ctx: Any, params: Dict[str, str]) -> Any:
    """One page of the activity list, one budget call reserved (hj._FAILED when the call failed)."""
    day = _budget_reserve(ctx, 1)
    counting = _Counting(ctx.garmin)
    try:
        return hj._Calls(ctx, job).call(lambda: sc.activities_call(counting)(params=params))
    finally:
        _budget_add(ctx.store, day, counting.calls - 1)


def _list_pages(job: Any, ctx: Any, start: dt.date, end: dt.date) -> Optional[List[Any]]:
    """The window's activity list, LIST_LIMIT a page until a short page (review 1.4.1 C12: a window with more
    activities than one page lost the rest for good), at most LIST_PAGES pages. None when a page failed (the
    next sweep tries the window again)."""
    out: List[Any] = []
    for page in range(LIST_PAGES):
        params = {
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
            "start": str(page * LIST_LIMIT),
            "limit": str(LIST_LIMIT),
        }
        raw = _list_page(job, ctx, params)
        if raw is hj._FAILED:
            return None
        rows = raw if isinstance(raw, list) else []
        out.extend(rows)
        if len(rows) < LIST_LIMIT:
            return out
    LOG.warning("analysis: a scan window has more than %d activities; the older ones are not scanned", len(out))
    return out


def prepare_scan(job: Any, ctx: Any) -> Dict[str, Any]:
    """The window's activity list: one Garmin call a page of LIST_LIMIT (none when the window lies before the
    backfill's first day)."""
    today = _today()
    start, end = _window(job, today)
    if end < start:
        return {"end": end.isoformat(), "items": []}
    raw = _list_pages(job, ctx, start, end)
    if raw is None:
        return {"end": end.isoformat(), "items": None}
    import weekly_status

    items = [
        {"id": a["id"], "sport": a["sport"]}
        for a in weekly_status.parse_activities(raw, sc.zone())
        if a.get("sport") in SPORTS and sc.path_int_id(a.get("id")) is not None and start <= a["date"] <= end
    ]
    return {"end": end.isoformat(), "items": items}


def scan(job: Any, ctx: Any) -> None:
    p = job.payload or {}
    store, conn = ctx.store, ctx.conn
    fp = hj._account(ctx)
    analyzer = ast.analyzer()
    if not fp or analyzer is None:
        return
    today = _today()
    start, end = _window(job, today)
    prepared = getattr(ctx, "prepared", None)
    if not isinstance(prepared, dict) or prepared.get("end") != end.isoformat():
        prepared = prepare_scan(job, ctx)
    items = prepared.get("items")
    if items is None:
        LOG.info("analysis: an activity list failed; the next sweep tries the window again")
        return
    ids = [sc.path_int_id(a["id"]) for a in items]
    wanted = sorted({i for i in ids if i is not None})
    have = _store(ctx).stored(fp, wanted, analyzer.rules_version, conn=conn) if wanted else set()
    have |= nothing_to_store(store, analyzer.rules_version, conn=conn)  # Garmin had nothing to store: no laps
    for aid in wanted:
        if aid not in have:
            _enqueue(ctx, "analysis_one", f"analysis_one:{aid}", {"activity_id": aid})
    if p.get("chain") and end >= start:
        first = _first_day(today)
        store.meta_set(META_OLDEST, start.isoformat(), conn=conn)
        nxt = start - dt.timedelta(days=1)
        if nxt >= first:
            _enqueue(ctx, "analysis_scan", f"analysis_scan:{nxt.isoformat()}", {"end": nxt.isoformat(), "chain": True})
    LOG.info("analysis: a scan queued %d analysis(es)", len([i for i in wanted if i not in have]))


# --- analysis_one ---------------------------------------------------------------------------------------------


def _target(job: Any, ctx: Any) -> Tuple[Optional[str], Optional[ast.Analyzer], int, bool]:
    aid = sc.path_int_id((job.payload or {}).get("activity_id"))
    if aid is None:
        raise hj._permanent(tool_errors.BAD_INPUT)
    fp = hj._account(ctx)
    analyzer = ast.analyzer()
    if not fp or analyzer is None:
        return fp, analyzer, aid, False
    have = _store(ctx).stored(fp, [aid], analyzer.rules_version, conn=getattr(ctx, "conn", None))
    return fp, analyzer, aid, aid not in have


def prepare_one(job: Any, ctx: Any) -> Dict[str, Any]:
    """The analysis (Garmin calls through ctx.garmin), before the job's transaction; none when stored."""
    _fp, analyzer, aid, needed = _target(job, ctx)
    if not needed or analyzer is None:
        return {"activity_id": aid, "got": None}
    day = _budget_reserve(ctx, CALLS_PER_ANALYSIS)
    counting = _Counting(ctx.garmin)
    failure: Optional[BaseException] = None
    try:
        answer, extract = analyzer.analyze(counting, aid)
    except Exception as exc:
        failure = _analyze_failure(counting, exc)
        if failure is exc:
            raise
        if getattr(failure, "group", None) == tool_errors.NO_DATA:
            _mark_nothing(ctx.store, analyzer.rules_version, aid)
    finally:
        _budget_add(ctx.store, day, counting.calls - CALLS_PER_ANALYSIS)
    if failure is None:
        failure = counting.blocked  # a source was refused: the answer is short of it; the worker loop waits
    if failure is not None:
        raise failure  # outside the except: the exception keeps its own chain (classify_exception reads it)
    return {"activity_id": aid, "got": (answer, extract)}


def _analyze_failure(counting: _Counting, exc: BaseException) -> BaseException:
    """What a failed analysis raises to the worker loop: a guard refusal or a Defer as it came (no attempt
    used); else the first Garmin failure that was not "no data" (retried by its group); else, when Garmin had
    nothing (sc.NoData: no such activity; ValueError: no date or no laps to store), worker.Permanent no_data,
    never retried. prepare_one then marks the activity (META_NOTHING), and the scans under the same rules skip it."""
    if counting.blocked is not None:
        return counting.blocked
    if counting.failed is not None:
        return counting.failed
    if isinstance(exc, (sc.NoData, ValueError)) and not hj._passthrough(exc):
        return hj._permanent(tool_errors.NO_DATA)
    return exc


def analyze_one(job: Any, ctx: Any) -> None:
    fp, analyzer, aid, needed = _target(job, ctx)
    if not needed or analyzer is None or not fp:
        return
    prepared = getattr(ctx, "prepared", None)
    if not isinstance(prepared, dict) or prepared.get("activity_id") != aid or prepared.get("got") is None:
        if prepared is not None:
            raise hj._defer(hj.PREPARE_LOST_WAIT_S, "prepare_stale")
        prepared = prepare_one(job, ctx)
        if prepared.get("got") is None:
            return
    answer, extract = prepared["got"]
    try:
        row = ast.make_row(aid, analyzer.rules_version, answer, extract)
    except ValueError:
        raise hj._permanent(tool_errors.BAD_INPUT) from None
    _store(ctx).save(fp, row, bound=False, conn=ctx.conn)


# --- analysis_rederive ----------------------------------------------------------------------------------------


def rederive_rows(astore: Any, fp: str, analyzer: ast.Analyzer, limit: int, conn: Any = None) -> Dict[str, int]:
    """Re-derive up to `limit` of the account's rows of another rules or metrics version from their extract:
    {"rederived", "deleted", "seen"}. No Garmin call."""
    rows = astore.stale(fp, analyzer.rules_version, at.METRICS_VERSION, limit, conn=conn)
    out = {"rederived": 0, "deleted": 0, "seen": len(rows)}
    for row in rows:
        old = row["rules_version"]
        try:
            answer = row["result"] if old == analyzer.rules_version else analyzer.derive(dict(row["extract"]))
            new = ast.make_row(int(row["activity_id"]), analyzer.rules_version, answer, row["extract"])
        except Exception as exc:  # noqa: BLE001 - an extract the rules cannot read: the scan analyses it again
            LOG.info("analysis: a stored extract could not be re-derived (%s); it is deleted", type(exc).__name__)
            astore.delete(fp, int(row["activity_id"]), old, conn=conn)
            out["deleted"] += 1
            continue
        astore.replace(fp, old, new, conn=conn)
        out["rederived"] += 1
    return out


def rederive(job: Any, ctx: Any) -> None:
    fp = hj._account(ctx)
    analyzer = ast.analyzer()
    if not fp or analyzer is None:
        return
    out = rederive_rows(_store(ctx), fp, analyzer, REDERIVE_BATCH, conn=ctx.conn)
    LOG.info("analysis: re-derived %d stored analysis(es), deleted %d", out["rederived"], out["deleted"])
    if out["seen"] >= REDERIVE_BATCH:
        n = int((job.payload or {}).get("n") or 0) + 1
        _enqueue(ctx, "analysis_rederive", _rederive_key(analyzer.rules_version, n), {"n": n}, priority=0)


# --- scheduling and registration -----------------------------------------------------------------------------


def scheduled_jobs(today: dt.date, environ: Optional[Any] = None) -> List[Tuple[str, str, Dict[str, Any]]]:
    """The daily analysis_sweep, with the switch on; [] without."""
    if not switch_on(environ):
        return []
    analyzer = ast.analyzer()
    payload: Dict[str, Any] = {"m": at.METRICS_VERSION}
    if analyzer is not None:
        payload["rules"] = str(analyzer.rules_version)
    return [("analysis_sweep", f"analysis_sweep:{today.isoformat()}", payload)]


def switched_off(job: Any, ctx: Any) -> None:
    """The handler of the four kinds on a worker without ANALYSIS_STORE=on: the job is done and does nothing (the
    app may have the switch on and queue the daily sweep; nothing must stay queued for ever). The sweep is first
    put back for up to hj.PUT_BACK_MAX_S: when the owner turns the switch on, the app restarts first and queues it,
    and the worker that completed it before its own restart left the day without a scan."""
    if job.kind == "analysis_sweep":
        LOG.info("analysis: sweep put back: ANALYSIS_STORE is not on for this worker")
        hj.put_back(job, SWITCH_OFF_WAIT_S, "switch_off")
    LOG.info("analysis: a %s job did nothing: ANALYSIS_STORE is not on for this worker", job.kind)


def register_jobs(register: Callable[..., Any], environ: Optional[Any] = None) -> None:
    """Called by worker.load_handlers(): the four kinds with ANALYSIS_STORE=on; without it, each kind completes as
    a no-op (switched_off, no Garmin call), so jobs queued by an app with the switch on never strand."""
    if not switch_on(environ):
        for kind in KINDS:
            register(kind, switched_off, garmin=False)
        return
    register("analysis_sweep", sweep, garmin=False)
    register("analysis_scan", scan, garmin=True, prepare=prepare_scan)
    register("analysis_one", analyze_one, garmin=True, prepare=prepare_one)
    register("analysis_rederive", rederive, garmin=False)
