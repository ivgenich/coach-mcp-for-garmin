"""get_metric_trend and the live store hook (1.4.0, ANALYSIS_STORE=on): trends over stored activity analyses.

launch.py registers get_metric_trend only with the switch on (feature_startup.register_analysis_tools), in both
Garmin modes; with it off the tool is absent and after_analysis() does nothing, so analyze_activity's answers are
the same byte for byte. get_metric_trend reads only the stored rows (analysis_store), never re-analyses and never
mixes rules versions (analysis_trend.build_trend). Its errors are fixed texts: a bad argument is "Invalid input"
with a fixed detail, the database and account failures are "No data:" texts. Log lines are fixed texts with the
exception's class name only.

The account is found as for the check-ins (checkin_tools.CheckinService.account: the signed-in Garmin profile's
fingerprint, at most one guarded Garmin call every 6 hours, refused when history.meta records another account).

after_analysis(activity_id, answer, extract, owner): analyze_activity calls it after it built its answer, with the
same compact extract the worker stores and the owner profile Garmin names for the activity. With the switch on it
stores the analysis (analysis_store.make_row) under the answer's rules_version, unless Garmin names an owner that
is not this server's account (another person's public or shared activity: not this athlete's trend), the
activity is dated past the retention, or a source of the stored parts failed in this call (the calendar, the
planned workout, a ride's FTP, the feedback store) and a row of that rules version is already stored; any failure
is one log line and changes nothing in the answer.

forget_activity(account_fp, activity_id): log_feedback's clear calls it; it deletes that activity's stored
analyses (their extract may hold the declared lengths and equipment). The next scan of the history worker
analyses the activity again, without the feedback.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hmac
import logging
import threading
from typing import Any, Callable, Dict, Mapping, Optional

import analysis_store as ast
import analysis_trend as at
import checkin_store as cs
import garmin_guard
import plan_store as ps
import status_common as sc
import tool_errors

log = logging.getLogger("garmin_ext.analysis")

SPAN_DAYS_MAX = 366
ERR_METRIC = "metric must be one of " + ", ".join(at.METRICS)
ERR_SPORT = "sport must be run, bike or swim, and one the metric applies to"
ERR_FILTER = (
    "filter: a stroke (freestyle, backstroke, breaststroke, butterfly) for the swim metrics, an effort for "
    "best_effort (bike: power_1min, power_5min, power_20min; run: pace_1km, pace_5km, pace_10km; swim: "
    "pace_100m, pace_400m), else empty"
)
ERR_DATES = f"start_date and end_date must be YYYY-MM-DD, start_date not after end_date, end_date not after today, at most {SPAN_DAYS_MAX} days"

TEXT_NO_ACCOUNT = (
    "No data: this server does not know which Garmin account the stored analyses belong to yet (Garmin named no "
    "account in today's or yesterday's daily summary). Try again after the watch syncs."
)
TEXT_OTHER_ACCOUNT = (
    "No data: the data stored on this server belongs to another Garmin account than the one it is signed in to, "
    "so the stored analyses are off. The server owner can sign in to that account again, or start over with "
    "HISTORY_FORGET=yes (docs/history-search.md#forgetting)."
)
# The local database (LOCAL_DB): HISTORY_FORGET needs DATABASE_URL, so the way out is deleting the file.
TEXT_OTHER_ACCOUNT_LOCAL = (
    "No data: the local database belongs to another Garmin account than the one this server is signed in to, so "
    "the stored analyses are off. Sign in to that account again, or quit Claude and delete the database file to "
    "start over (docs/local-database.md)."
)
TEXT_DB = "No data: the analysis database did not answer. Try again in a few minutes."
TEXT_STARTING = "No data: the analysis database is still starting (its table is being created). Try again in a minute."

DEFINITIONS = {
    "swim_strokes_per_25m": (
        "analyze_activity's median strokes per 25 m of the normal lengths (no fins, drill, kick, rest or length-error "
        "lengths; the athlete's declared classes when logged)."
    ),
    "swim_seconds_per_25m": (
        "analyze_activity's median seconds per 25 m of the normal lengths (no fins, drill, kick, rest or "
        "length-error lengths; the athlete's declared classes when logged)."
    ),
    "ef": (
        "Efficiency factor: bike normalized power / average HR, run average speed (m/min) / average HR; steady "
        "sessions of 20 min or more only."
    ),
    "decoupling": (
        "Lap-based aerobic decoupling (Friel, Pw:Hr and Pa:Hr): (EF of the second half - EF of the first half) / EF "
        "of the first half x 100, halves by timer time from lap averages; negative = heart rate rose relative to "
        "output, the sign get_weekly_status uses. Sessions of 60 min or more only."
    ),
    "interval_compliance": (
        "analyze_activity's sets: each set's % of target (its mean / the middle of its target range), averaged over "
        "the sets weighted by reps. Runs and rides with a linked planned workout."
    ),
    "best_effort": (
        "Lap-based: the best average over whole consecutive laps, rest and recovery laps in their place, lasting "
        "at least the effort's time (W) or covering its distance (s for that distance); not per-second data."
    ),
}
NOTE = (
    "From this server's stored analyses only, one rules version; sessions without a value are in missing with the "
    "reason. slope_per_week, change and change_pct come from a least-squares line over the dates (decoupling: "
    "change in points, change_pct null); better says which way is better. Report the numbers as given. Training "
    "data only, not medical advice."
)
DESCRIPTION = (
    "Trend of one session metric from this server's stored activity analyses (never Garmin, never re-analysed): "
    "metric swim_strokes_per_25m or swim_seconds_per_25m (swim, normal lengths), ef, decoupling or "
    "interval_compliance (run, bike), best_effort (run, bike, swim); sport run, bike or swim; start_date and end_date "
    "YYYY-MM-DD; filter: a stroke for the swim metrics, the effort for best_effort (e.g. power_5min, pace_1km). "
    "Answers the series (date, value, activity_id), n, slope_per_week, change, change_pct (null for decoupling), "
    "better (lower, higher, closer_to_0 or closer_to_100), the date range and the sessions left out in missing "
    "with a reason. Report the numbers as given; with too_little_data do not call them a trend: give its note_en. "
    "A session listed as older_rules_not_rederived_yet is stored "
    "again under the current rules by calling analyze_activity for it."
)


def check_args(
    metric: Any, sport: Any, start_date: Any, end_date: Any, filt: Any, today: dt.date
) -> tuple[str, str, str, dt.date, dt.date]:
    """(metric, sport, filter, start, end), else ValueError with a fixed detail."""
    if not isinstance(metric, str) or metric.strip() not in at.METRICS:
        raise ValueError(ERR_METRIC)
    m = metric.strip()
    s = sport.strip().lower() if isinstance(sport, str) else ""
    if s not in at.METRIC_SPORTS[m]:
        raise ValueError(ERR_SPORT)
    f = filt.strip().lower() if isinstance(filt, str) else "" if filt is None else None
    if f is None:
        raise ValueError(ERR_FILTER)
    if m.startswith("swim_"):
        ok = f == "" or f in at.STROKES
    elif m == "best_effort":
        ok = f in at.EFFORTS.get(s, {})
    else:
        ok = f == ""
    if not ok:
        raise ValueError(ERR_FILTER)
    a = sc.strict_date(str(start_date).strip())
    b = sc.strict_date(str(end_date).strip())
    if a is None or b is None:
        raise ValueError(ERR_DATES)
    if a > b or b > today or (b - a).days + 1 > SPAN_DAYS_MAX:
        raise ValueError(ERR_DATES)
    return m, s, f, a, b


class AnalysisService:
    """get_metric_trend's work and the live store hook, with the store, the clock, the Garmin client and the
    call guard passed in (tests use fakes)."""

    def __init__(
        self,
        store: Callable[[], Any],
        today: Callable[[], dt.date],
        get_client: Optional[Callable[[], Any]] = None,
        guard: Optional[Callable[[], Any]] = None,
        *,
        key_mode: bool = False,
    ) -> None:
        import checkin_tools

        self._store = store
        self._today = today
        self._key_mode = key_mode
        # Only its account(): the same lookup and binding as the check-ins (module docstring).
        self._accounts = checkin_tools.CheckinService(store, today, get_client, guard, key_mode=key_mode)

    def _failure_text(self, exc: Exception, store: Any) -> str:
        import checkin_tools

        if isinstance(exc, checkin_tools.NoAccount):
            return TEXT_NO_ACCOUNT
        if isinstance(exc, (cs.AccountRefused, ast.AccountRefused)):
            self._accounts.forget_account()
            return TEXT_OTHER_ACCOUNT_LOCAL if getattr(store, "LOCAL", False) else TEXT_OTHER_ACCOUNT
        if isinstance(exc, garmin_guard.GuardBlocked):
            return tool_errors.client_text(tool_errors.RATE_LIMITED)
        if isinstance(exc, checkin_tools.GarminLookupFailed):
            if exc.group in (tool_errors.LOGIN, tool_errors.RATE_LIMITED, tool_errors.UNAVAILABLE):
                return tool_errors.client_text(exc.group, key_mode=self._key_mode)
            log.warning("analysis: get_metric_trend: the Garmin account could not be read (%s)", exc.group)
            return TEXT_NO_ACCOUNT
        label = exc.label() if isinstance(exc, ps.StoreError) else type(exc).__name__
        log.warning("analysis: get_metric_trend failed (%s)", label)
        try:
            return TEXT_DB if store is None or store.ready() else TEXT_STARTING
        except Exception:  # noqa: BLE001 - the database is down: the generic text
            return TEXT_DB

    def trend(self, metric: Any, sport: Any, start_date: Any, end_date: Any, filt: Any = "") -> str:
        import checkin_tools

        try:
            m, s, f, a, b = check_args(metric, sport, start_date, end_date, filt, self._today())
        except ValueError as exc:
            return tool_errors.bad_input_text(str(exc))
        analyzer = ast.analyzer()
        store = None
        try:
            store = self._store()
            fp = self._accounts.account(store)
            rows = store.trend_rows(fp, s, a, b)
        except (
            checkin_tools.NoAccount,
            checkin_tools.GarminLookupFailed,
            cs.AccountRefused,
            ast.AccountRefused,
            garmin_guard.GuardBlocked,
            ps.StoreError,
            ValueError,
            OSError,
        ) as exc:
            return self._failure_text(exc, store)
        rules = analyzer.rules_version if analyzer is not None else _newest_rules(rows)
        out = at.build_trend(rows, m, s, f, a, b, rules or "none")
        out["definition"] = DEFINITIONS[m]
        out["note"] = NOTE
        return sc.compact_json(out)

    def record(
        self, activity_id: Any, answer: Any, extract: Any, owner: Optional[str] = None, *, keep_stored: bool = False
    ) -> bool:
        """Store one live analysis; False (one log line) when it was not stored. `owner`: the profile id Garmin
        names as the activity's owner; when it is not this server's account nothing is stored. keep_stored (a
        source failed in this call): a row of the same rules version already stored stays. Never raises."""
        try:
            aid = sc.path_int_id(activity_id)
            rules = answer.get("rules_version") if isinstance(answer, Mapping) else None
            if aid is None or not isinstance(rules, str):
                raise ValueError("analysis: no activity id or rules version")
            row = ast.make_row(aid, rules, answer, extract)
            store = self._store()
            fp = self._accounts.account(store)
            if owner is not None and not hmac.compare_digest(str(store.account_fp(owner)), fp):
                log.info("analysis: not stored: Garmin names another owner for the activity")
                return False
            if keep_stored and aid in store.stored(fp, [aid], rules):
                log.info("analysis: not stored: a source failed in this call, the stored analysis stays")
                return False
            if store.save(fp, row) is False:
                log.info("analysis: not stored: the activity is older than the history's retention")
                return False
        except Exception as exc:  # noqa: BLE001 - the answer never depends on the store
            label = exc.label() if isinstance(exc, ps.StoreError) else type(exc).__name__
            log.warning("analysis: the analysis was not stored (%s)", label)
            return False
        return True

    def forget(self, account_fp: Any, activity_id: int) -> int:
        """Delete the account's stored analyses of one activity (forget_activity); may raise the store's errors."""
        return int(self._store().forget(account_fp, activity_id))


def _newest_rules(rows: Any) -> Optional[str]:
    """Without a wired analyzer: the rules version of the newest stored row (one version, never a mix)."""
    best: Optional[Dict[str, Any]] = None
    for row in rows:
        if best is None or (row["day"], row["activity_id"]) > (best["day"], best["activity_id"]):
            best = row
    return str(best["rules_version"]) if best is not None else None


# --- the live hook ------------------------------------------------------------------------------------------

_RECORDER: Dict[str, Optional[AnalysisService]] = {"svc": None}


def after_analysis(
    activity_id: Any, answer: Any, extract: Any, owner: Optional[str] = None, *, keep_stored: bool = False
) -> None:
    """analyze_activity's hook: with ANALYSIS_STORE=on store the analysis, else nothing. `owner`: the profile id
    Garmin names as the activity's owner (activity_feedback.owner_profile); keep_stored: a source of the stored
    parts failed in this call, so a row already stored under these rules stays. Never raises and never changes
    `answer`."""
    svc = _RECORDER["svc"]
    if svc is None:
        return
    try:
        svc.record(activity_id, answer, extract, owner, keep_stored=keep_stored)
    except Exception:  # noqa: BLE001 - record() never raises; this is the last guard
        log.warning("analysis: the store hook failed")


def forget_activity(account_fp: Any, activity_id: Any) -> int:
    """log_feedback's clear: delete the account's stored analyses of one activity (every rules version), as their
    extract may hold the athlete's declared lengths and equipment. With ANALYSIS_STORE off (nothing stored live)
    nothing. Returns the rows deleted; never raises (a failure is one log line and 0)."""
    svc = _RECORDER["svc"]
    if svc is None:
        return 0
    try:
        aid = sc.path_int_id(activity_id)
        if aid is None:
            return 0
        return svc.forget(account_fp, aid)
    except Exception as exc:  # noqa: BLE001 - the clear answer never depends on this store
        label = exc.label() if isinstance(exc, ps.StoreError) else type(exc).__name__
        log.warning("analysis: the stored analyses of a cleared activity were not deleted (%s)", label)
        return 0


def recording() -> bool:
    """True when after_analysis() stores (ANALYSIS_STORE=on registered the tool); analyze_activity asks first."""
    return _RECORDER["svc"] is not None


def configure(svc: Optional[AnalysisService]) -> None:
    _RECORDER["svc"] = svc


# --- registration -------------------------------------------------------------------------------------------

_STORE: Dict[str, Any] = {}
_STORE_LOCK = threading.Lock()


def store_from_config(cfg: Any) -> Any:
    """The app's PgAnalysisStore on DATABASE_URL, or with LOCAL_DB the local file's (local_db), built once, on the
    first call that needs it."""
    with _STORE_LOCK:
        if "store" not in _STORE:
            path = getattr(cfg, "local_db", None)
            if path:
                import local_db

                _STORE["store"] = local_db.store("analysis", path)
            else:
                _STORE["store"] = ast.PgAnalysisStore(getattr(cfg, "database_url", None) or "")
        return _STORE["store"]


def _today() -> dt.date:
    return sc.today_local(sc.zone())


def register(
    adder: Callable[..., Any],
    cfg: Any,
    get_client: Optional[Callable[[], Any]] = None,
    *,
    guard: Optional[Callable[[], Any]] = None,
    key_mode: bool = False,
    store: Any = None,
    today: Optional[Callable[[], dt.date]] = None,
) -> AnalysisService:
    """Register get_metric_trend through adder(fn, name=..., description=...) (launch.py's) and turn the live
    store hook on. store and today replace the Postgres store and the clock (tests). Returns the service."""
    import mcp2_compat

    store_fn = (lambda: store) if store is not None else (lambda: store_from_config(cfg))
    svc = AnalysisService(store_fn, today or _today, get_client, guard, key_mode=key_mode)

    @mcp2_compat.server_loop
    async def get_metric_trend(metric: str, sport: str, start_date: str, end_date: str, filter: str = "") -> str:
        return await asyncio.to_thread(svc.trend, metric, sport, start_date, end_date, filter)

    adder(get_metric_trend, name="get_metric_trend", description=DESCRIPTION)
    configure(svc)
    import workout_copy_tools

    workout_copy_tools.configure(workout_copy_tools.CopyService(store_fn, svc._accounts.account))
    return svc
