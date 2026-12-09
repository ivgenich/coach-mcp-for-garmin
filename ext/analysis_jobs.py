"""Stored activity analyses (1.4.0, ANALYSIS_STORE=on): the history worker's jobs that fill and keep the store.

worker.load_handlers() imports this module and calls register_jobs(register); it registers the four kinds only
when ANALYSIS_STORE=on in the worker's environment. history_jobs.scheduled_jobs() adds the daily analysis_sweep
with the switch on, and history_jobs.sweep() deletes the rows past the history's retention either way.

- analysis_sweep {} (no Garmin): the retention, an analysis_rederive when a stored row has another rules or
  metrics version, the scan of the last SCAN_DAYS days (new activities), and the next older scan while the
  backfill has not reached BACKFILL_DAYS back (meta META_OLDEST: the oldest day a scan finished).
- analysis_scan {"end", "chain"?}: one Garmin call, the activity list of the SCAN_DAYS days ending `end` (never
  before the backfill's first day); an analysis_one for each run, ride or swim not stored under the current
  rules; with "chain", META_OLDEST moves to the window's first day and the next older window is queued. A list
  that failed moves nothing: the next sweep queues the same window again.
- analysis_one {"activity_id"}: Analyzer.analyze(client, id) on the worker's guarded client, then the row
  (analysis_store.make_row), in the job's transaction. An activity already stored under the current rules is not
  fetched again.
- analysis_rederive {"n"?}: up to REDERIVE_BATCH rows of another rules or metrics version re-derived from their
  extract (Analyzer.derive), no Garmin call; it queues itself again while rows remain. A row whose extract the
  rules cannot read is deleted, and the next scan analyses that activity again.

Pacing: every Garmin call goes through the worker's GuardedGarmin, so garmin_guard paces it like index_day's
(one call every 5 s for all workers together, at most 300 a local day, only from 12:00 to 22:00 local, and a
pause after a rate limit or a login failure). Sharing that budget with index_day: the scan and analysis jobs are
queued at PRIORITY (below index_day's 0, so a queued index_day job is always claimed first), and they use at
most DAILY_SHARE of the 300 daily calls (meta META_BUDGET counts them per local day; an analysis reserves
CALLS_PER_ANALYSIS before it starts). Past the share the job waits for the next window (12:00 local) without
using an attempt. Resumable and idempotent: job keys are the window end and the activity id, a stored activity
is skipped, and every write and follow-up job is in the job's own transaction.

Logs: counts and fixed texts only, never an id, a date of an activity or a value.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import analysis_store as ast
import analysis_trend as at
import history_jobs as hj
import history_store as hs
import status_common as sc
import tool_errors

LOG = logging.getLogger("garmin_ext.analysis")

SWITCH_ENV = "ANALYSIS_STORE"
KINDS = ("analysis_sweep", "analysis_scan", "analysis_one", "analysis_rederive")
BACKFILL_DAYS = 183  # six months
SCAN_DAYS = 14
LIST_LIMIT = 100
PRIORITY = -10
DAILY_SHARE = 150  # of garmin_guard.BUCKET_DAILY_MAX (300): index_day keeps the rest
CALLS_PER_ANALYSIS = 4
REDERIVE_BATCH = 200
META_BUDGET = "analysis_calls"  # "YYYY-MM-DD:n": the Garmin calls the analysis jobs used that local day
META_OLDEST = "analysis_scanned_from"  # the oldest day the backfill's scans finished
_KEY_UNSAFE = re.compile(r"[^A-Za-z0-9_:.-]")
SPORTS = frozenset(at.SPORTS)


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


def _budget_add(store: Any, today: dt.date, calls: int) -> None:
    """Add `calls` to today's count, in its own transaction (a failed job's calls count too)."""
    if calls <= 0:
        return
    with store.transaction() as conn:
        used = budget_used(store, today, conn)
        store.meta_set(META_BUDGET, f"{today.isoformat()}:{used + calls}", conn=conn)


def _budget_check(ctx: Any, calls: int) -> None:
    """jobqueue.Defer until the next window start when `calls` more would pass DAILY_SHARE today."""
    today = _today()
    if budget_used(ctx.store, today) + calls <= DAILY_SHARE:
        return
    import garmin_guard

    now = time.time()
    wait = max(60.0, garmin_guard.next_window_start(now, sc.zone()) - now)
    raise hj._defer(wait, "analysis_budget")


class _Counting:
    """ctx.garmin with a count of the calls made through it (the budget). Attributes pass through."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.calls = 0

    def __getattr__(self, name: str) -> Any:
        target = getattr(self._inner, name)
        if not callable(target):
            return target

        def call(*args: Any, **kwargs: Any) -> Any:
            self.calls += 1
            return target(*args, **kwargs)

        call.__name__ = name
        return call


# --- analysis_sweep -------------------------------------------------------------------------------------------


def _rederive_key(rules: str, n: int) -> str:
    return f"analysis_rederive:{_KEY_UNSAFE.sub('-', rules)}:m{at.METRICS_VERSION}:{n}"


def sweep(job: Any, ctx: Any) -> None:
    store, conn = ctx.store, ctx.conn
    if store.meta_get(hs.META_MISMATCH, conn=conn) == "yes":
        LOG.info("analysis: sweep skipped: the Garmin account changed")
        return
    astore = _store(ctx)
    astore.retention(_today())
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
    LOG.info("analysis: sweep queued %d job(s)", queued)


def _oldest(store: Any, conn: Any) -> Optional[dt.date]:
    raw = store.meta_get(META_OLDEST, conn=conn)
    try:
        return dt.date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


# --- analysis_scan --------------------------------------------------------------------------------------------


def _window(job: Any, today: dt.date) -> Tuple[dt.date, dt.date]:
    end = hj._date((job.payload or {}).get("end"))
    if end > today:
        raise hj._permanent(tool_errors.BAD_INPUT)
    start = max(end - dt.timedelta(days=SCAN_DAYS - 1), _first_day(today))
    return start, end


def prepare_scan(job: Any, ctx: Any) -> Dict[str, Any]:
    """The window's activity list: one Garmin call (none when the window lies before the backfill's first day)."""
    today = _today()
    start, end = _window(job, today)
    if end < start:
        return {"end": end.isoformat(), "items": []}
    _budget_check(ctx, 1)
    counting = _Counting(ctx.garmin)
    calls = hj._Calls(ctx, job)
    params = {"startDate": start.isoformat(), "endDate": end.isoformat(), "start": "0", "limit": str(LIST_LIMIT)}
    try:
        raw = calls.call(lambda: sc.activities_call(counting)(params=params))
    finally:
        _budget_add(ctx.store, today, counting.calls)
    if raw is hj._FAILED:
        return {"end": end.isoformat(), "items": None}
    import weekly_status

    items = [
        {"id": a["id"], "sport": a["sport"]}
        for a in weekly_status.parse_activities(raw or [], sc.zone())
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
    _budget_check(ctx, CALLS_PER_ANALYSIS)
    counting = _Counting(ctx.garmin)
    try:
        answer, extract = analyzer.analyze(counting, aid)
    finally:
        _budget_add(ctx.store, _today(), counting.calls)
    return {"activity_id": aid, "got": (answer, extract)}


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
    return [("analysis_sweep", f"analysis_sweep:{today.isoformat()}", {})]


def register_jobs(register: Callable[..., Any], environ: Optional[Any] = None) -> None:
    """Called by worker.load_handlers(): the four kinds, only with ANALYSIS_STORE=on."""
    if not switch_on(environ):
        return
    register("analysis_sweep", sweep, garmin=False)
    register("analysis_scan", scan, garmin=True, prepare=prepare_scan)
    register("analysis_one", analyze_one, garmin=True, prepare=prepare_one)
    register("analysis_rederive", rederive, garmin=False)
