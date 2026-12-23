"""The Garmin call guard's shared state in Postgres, and the same rules in memory.

garmin_guard.GarminGuard asks its SharedState for: get_cooldowns() -> {group: until} (one slot per group in
COOLDOWN_GROUPS; get_cooldown() -> (until, group) or (None, None) is the slot that keeps workers out longest),
set_cooldown(until, group) (never shortens that group's slot, never touches the other), clear_cooldown(group)
(that group's slot only), heartbeat_live(force=False), last_live(),
take_token(now) -> bool and take_token_decision(now) -> Decision (the guard prefers the Decision: its reason and
retry_at become GuardBlocked's group and until, so the daily cap waits for the next 12:00 local, not 5 s). With history on, every process (the MCP server and each worker) uses PgSharedState, so a
rate limit seen anywhere pauses everyone and the workers share one token bucket. Times are epoch seconds.

One row, history.guard_state (id = 1), holds it all. take_token() locks that row (SELECT ... FOR UPDATE), so
however many workers run, these rules hold for all of them together (GarminGuard checks the first three before it
asks for a token; take_token checks them again inside the lock, so a race between two processes cannot slip by):
- the quiet window: tokens only from WINDOW_START to WINDOW_END local time (REPORT_TZ), 12:00-22:00;
- no token while a cooldown runs (rate_limited 6 h, login 24 h, set by any process; each in its own column, so a
  login failure never ends a rate limit's block and a rate limit never ends a login pause);
- no token while a live (MCP tool) call ran in the last LIVE_GAP_S seconds: live calls first;
- at most one token every SPACING_S seconds (a bucket of one token refilled every 5 s);
- at most DAY_CAP tokens a local day.
The row also keeps how the last Garmin calls ended, from every process (last_ok_at, last_fail_at and
last_fail_group, one of garmin_notices.GROUPS): record_outcome() and get_outcomes(), for the owner's setup page
and `launch.py --garmin-status`. Times and fixed group names only.
decide() is that rule as a pure function; PgSharedState runs it inside the row lock, LocalSharedState under a
threading.Lock (tests, and the live path's copy).

Two modes:
- live=True (the MCP server): never waits on Postgres and never raises. Reads answer from the in-memory copy;
  writes (set_cooldown, clear_cooldown, the live heartbeat) go to one background thread, which also refreshes the
  copy from the row at most every REFRESH_S. A database error logs one line (the error's class name) and the copy
  stays in charge.
- live=False (a worker): synchronous, and a database error is raised, so GarminGuard refuses the worker
  (GUARD_UNAVAILABLE): a worker never calls Garmin without the shared bucket.

Standard library only at import time (psycopg is imported through jobqueue.connect when used).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import logging
import queue as queue_mod
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple, TypeVar, cast
from zoneinfo import ZoneInfo

import garmin_notices

log = logging.getLogger("garmin_ext.guard")

T = TypeVar("T")

SPACING_S = 5.0
DAY_CAP = 300
WINDOW_START = 12  # local hour, inclusive
WINDOW_END = 22  # local hour, exclusive
LIVE_GAP_S = 60.0
LIVE_WRITE_S = 10.0  # the live heartbeat reaches the database at most this often (unless forced)
REFRESH_S = 15.0  # the live path's copy of the shared row is at most this old (when asked)
OUTCOME_WRITE_S = 60.0  # a success reaches the row at most this often (a failure always does)

# Why take_token_decision() said no (fixed names, the same as garmin_guard's GuardBlocked groups where they
# overlap).
OK, WINDOW, COOLDOWN, LIVE, SPACING, DAY_CAP_REACHED = (
    "ok",
    "quiet_window",
    "cooldown",
    "live_busy",
    "bucket",
    "daily_cap",
)

# The cooldown groups, each with its own column (garmin_guard's RATE_LIMITED and LOGIN).
COOLDOWN_GROUPS = ("rate_limited", "login")
_COLUMN = {"rate_limited": "rate_limited_until", "login": "login_until"}

# cooldown_until/cooldown_group are the one slot 1.2.3 and older kept for both groups. They are still written
# the way 1.2.3 wrote them (and read into their group's slot), so a process of an older version next to this
# one, or a rollback, keeps working; the per-group columns are the ones this version decides by. The ALTERs
# upgrade a table an older version made (CREATE TABLE IF NOT EXISTS leaves an existing one as it is).
GUARD_DDL = """
CREATE SCHEMA IF NOT EXISTS history;
CREATE TABLE IF NOT EXISTS history.guard_state (
    id              smallint PRIMARY KEY CHECK (id = 1),
    cooldown_until  double precision,
    cooldown_group  text CHECK (cooldown_group IS NULL OR cooldown_group ~ '^[a-z_]{1,32}$'),
    last_live_at    double precision,
    last_token_at   double precision,
    day_key         date,
    day_count       integer NOT NULL DEFAULT 0
);
ALTER TABLE history.guard_state ADD COLUMN IF NOT EXISTS rate_limited_until double precision;
ALTER TABLE history.guard_state ADD COLUMN IF NOT EXISTS login_until double precision;
ALTER TABLE history.guard_state ADD COLUMN IF NOT EXISTS last_ok_at double precision;
ALTER TABLE history.guard_state ADD COLUMN IF NOT EXISTS last_fail_at double precision;
ALTER TABLE history.guard_state ADD COLUMN IF NOT EXISTS last_fail_group text
    CHECK (last_fail_group IS NULL OR last_fail_group ~ '^[a-z_]{1,32}$');
INSERT INTO history.guard_state (id) VALUES (1) ON CONFLICT (id) DO NOTHING;
"""


@dataclasses.dataclass
class State:
    cooldowns: Dict[str, float] = dataclasses.field(default_factory=dict)  # group -> until, one slot each
    last_live_at: Optional[float] = None
    last_token_at: Optional[float] = None
    day_key: Optional[dt.date] = None
    day_count: int = 0


@dataclasses.dataclass(frozen=True)
class Decision:
    ok: bool
    reason: str
    retry_at: Optional[float]  # the earliest time a new try can succeed


def _local(now: float, tz: ZoneInfo) -> dt.datetime:
    return dt.datetime.fromtimestamp(now, tz)


def window_open(now: float, tz: ZoneInfo) -> bool:
    return WINDOW_START <= _local(now, tz).hour < WINDOW_END


def next_window_start(now: float, tz: ZoneInfo) -> float:
    """The next WINDOW_START:00 local time after `now` (today's if it is still ahead)."""
    local = _local(now, tz)
    day = local.date() if local.hour < WINDOW_START else local.date() + dt.timedelta(days=1)
    return dt.datetime.combine(day, dt.time(WINDOW_START), tzinfo=tz).timestamp()


def decide(
    state: State,
    now: float,
    tz: ZoneInfo,
    *,
    spacing_s: float = SPACING_S,
    day_cap: int = DAY_CAP,
    live_gap_s: float = LIVE_GAP_S,
) -> Decision:
    """May a worker make one Garmin call at `now`? On yes, `state` is updated (the token is taken)."""
    if not window_open(now, tz):
        return Decision(False, WINDOW, next_window_start(now, tz))
    running = [until for until in state.cooldowns.values() if now < until]
    if running:
        return Decision(False, COOLDOWN, max(running))
    if state.last_live_at is not None and now - state.last_live_at < live_gap_s:
        return Decision(False, LIVE, state.last_live_at + live_gap_s)
    today = _local(now, tz).date()
    count = state.day_count if state.day_key == today else 0
    if count >= day_cap:
        return Decision(False, DAY_CAP_REACHED, next_window_start(now, tz))
    if state.last_token_at is not None and now - state.last_token_at < spacing_s:
        return Decision(False, SPACING, state.last_token_at + spacing_s)
    state.last_token_at = now
    state.day_key, state.day_count = today, count + 1
    return Decision(True, OK, None)


def _check_group(group: str) -> None:
    if group not in _COLUMN:
        raise ValueError("garmin_guard_pg: a cooldown group is rate_limited or login")


def _merge_cooldown(state: State, until: float, group: str) -> None:
    """A group's cooldown only ever grows: a longer one already running in its slot is kept."""
    old = state.cooldowns.get(group)
    if old is None or until > old:
        state.cooldowns[group] = float(until)


def _longest(cooldowns: Dict[str, float]) -> Tuple[Optional[float], Optional[str]]:
    if not cooldowns:
        return None, None
    group = max(cooldowns, key=lambda g: (cooldowns[g], g))
    return cooldowns[group], group


class LocalSharedState:
    """The same rules in one process, under a lock (tests; PgSharedState's copy)."""

    def __init__(
        self,
        tz: ZoneInfo,
        *,
        clock: Callable[[], float] = time.time,
        spacing_s: float = SPACING_S,
        day_cap: int = DAY_CAP,
        live_gap_s: float = LIVE_GAP_S,
    ) -> None:
        self.tz = tz
        self._clock = clock
        self._lock = threading.Lock()
        self.state = State()
        self._limits: Dict[str, Any] = {"spacing_s": spacing_s, "day_cap": day_cap, "live_gap_s": live_gap_s}
        self.granted: List[float] = []  # tests: the time of every token handed out
        self.outcomes = garmin_notices.Recorder(clock)  # how the last Garmin calls ended (no file)

    def get_cooldowns(self) -> Dict[str, float]:
        """{group: until} of the cooldowns still running."""
        with self._lock:
            now = self._clock()
            return {g: u for g, u in self.state.cooldowns.items() if u > now}

    def get_cooldown(self) -> Tuple[Optional[float], Optional[str]]:
        return _longest(self.get_cooldowns())

    def set_cooldown(self, until: float, group: str) -> None:
        _check_group(group)
        with self._lock:
            _merge_cooldown(self.state, until, group)

    def clear_cooldown(self, group: str) -> None:
        with self._lock:
            self.state.cooldowns.pop(group, None)

    def heartbeat_live(self, force: bool = False) -> None:
        with self._lock:
            self.state.last_live_at = self._clock()

    def last_live(self) -> Optional[float]:
        with self._lock:
            return self.state.last_live_at

    def record_outcome(self, at: float, group: str) -> None:
        """How a Garmin call ended (garmin_notices): "ok" or one of garmin_notices.GROUPS."""
        self.outcomes.record(group, at)

    def get_outcomes(self) -> garmin_notices.Outcomes:
        return self.outcomes.outcomes()

    def take_token_decision(self, now: Optional[float] = None) -> Decision:
        with self._lock:
            now = self._clock() if now is None else now
            d = decide(self.state, now, self.tz, **self._limits)
            if d.ok:
                self.granted.append(now)
            return d

    def take_token(self, now: Optional[float] = None) -> bool:
        return self.take_token_decision(now).ok


_SQL_READ = (
    "SELECT cooldown_until, cooldown_group, last_live_at, last_token_at, day_key, day_count, "
    "rate_limited_until, login_until FROM history.guard_state WHERE id = 1"
)
_SQL_LOCK = _SQL_READ + " FOR UPDATE"
_SQL_TAKE = "UPDATE history.guard_state SET last_token_at = %(t)s, day_key = %(d)s, day_count = %(n)s WHERE id = 1"


def _sql_cooldown(group: str) -> str:
    """Start a cooldown of `group`: its column grows to %(u)s. The 1.2.3 pair is written as 1.2.3 wrote it
    (see GUARD_DDL); what it held first goes into its group's column (Postgres' GREATEST skips NULLs), so a
    cooldown an older process wrote there is not lost when this one replaces the pair."""
    slots = ", ".join(
        f"{column} = GREATEST({column}, CASE WHEN cooldown_group = '{other}' THEN cooldown_until END"
        + (", %(u)s)" if other == group else ")")
        for other, column in _COLUMN.items()
    )
    return (
        f"UPDATE history.guard_state SET {slots}, "
        "cooldown_group = CASE WHEN cooldown_until IS NULL OR cooldown_until < %(u)s "
        "THEN %(g)s ELSE cooldown_group END, cooldown_until = GREATEST(COALESCE(cooldown_until, %(u)s), %(u)s) "
        "WHERE id = 1"
    )


_SQL_COOLDOWN = {group: _sql_cooldown(group) for group in COOLDOWN_GROUPS}
_SQL_CLEAR = {
    group: (
        f"UPDATE history.guard_state SET {column} = NULL, "
        "cooldown_until = CASE WHEN cooldown_group = %(g)s THEN NULL ELSE cooldown_until END, "
        "cooldown_group = CASE WHEN cooldown_group = %(g)s THEN NULL ELSE cooldown_group END "
        "WHERE id = 1"
    )
    for group, column in _COLUMN.items()
}
_SQL_OUTCOMES_READ = "SELECT last_ok_at, last_fail_at, last_fail_group FROM history.guard_state WHERE id = 1"
_SQL_OK = "UPDATE history.guard_state SET last_ok_at = GREATEST(COALESCE(last_ok_at, %(t)s), %(t)s) WHERE id = 1"
# Every SET expression sees the row as it was, so the group follows the time it belongs to.
_SQL_FAIL = (
    "UPDATE history.guard_state SET "
    "last_fail_group = CASE WHEN last_fail_at IS NULL OR last_fail_at <= %(t)s THEN %(g)s ELSE last_fail_group END, "
    "last_fail_at = GREATEST(COALESCE(last_fail_at, %(t)s), %(t)s) WHERE id = 1"
)


def outcomes_from_row(row: Any) -> garmin_notices.Outcomes:
    """The row's three outcome values, checked (garmin_notices.clean)."""
    if row is None:
        return garmin_notices.Outcomes()
    return garmin_notices.clean({"last_ok_at": row[0], "last_fail_at": row[1], "last_fail_group": row[2]})


_SQL_LIVE = "UPDATE history.guard_state SET last_live_at = GREATEST(COALESCE(last_live_at, %(t)s), %(t)s) WHERE id = 1"


def _row_state(row: Any) -> State:
    if row is None:
        return State()
    state = State(last_live_at=row[2], last_token_at=row[3], day_key=row[4], day_count=row[5] or 0)
    for group, until in zip(COOLDOWN_GROUPS, (row[6], row[7])):
        if until is not None:
            _merge_cooldown(state, until, group)
    if row[0] is not None and row[1] in _COLUMN:  # the 1.2.3 pair, written by an older process
        _merge_cooldown(state, row[0], row[1])
    return state


# The job that ends the background thread (PgSharedState.close()).
_STOP = object()


class PgSharedState:
    """SharedState in history.guard_state. `live=True` for the MCP server (never waits on Postgres)."""

    def __init__(
        self,
        dsn: str,
        tz: ZoneInfo,
        *,
        live: bool = False,
        clock: Callable[[], float] = time.time,
        connect: Optional[Callable[[], Any]] = None,
        spacing_s: float = SPACING_S,
        day_cap: int = DAY_CAP,
    ) -> None:
        if connect is None:
            if not isinstance(dsn, str) or not dsn:
                raise ValueError("garmin_guard_pg: DATABASE_URL is not set")
            import jobqueue

            def connect() -> Any:
                return jobqueue.connect(dsn, application_name="coach-mcp-guard")

        self.tz = tz
        self._live = live
        self._clock = clock
        self._limits: Dict[str, Any] = {"spacing_s": spacing_s, "day_cap": day_cap}
        self._connect = connect
        self.local = LocalSharedState(tz, clock=clock, spacing_s=spacing_s, day_cap=day_cap)
        self._logged = False
        self._last_live_write: Optional[float] = None
        self._last_refresh: Optional[float] = None
        self._last_ok_write: Optional[float] = None
        self._last_outcome_refresh: Optional[float] = None
        self._jobs: Optional[queue_mod.Queue[Any]] = None
        self._thread: Optional[threading.Thread] = None
        self._start_lock = threading.Lock()
        self._closed = False

    def __repr__(self) -> str:
        return "PgSharedState(<dsn hidden>)"

    # --- database helpers
    def _run(self, fn: Callable[[Any], T]) -> T:
        """fn(conn) in one transaction."""
        c = self._connect()
        try:
            with c.transaction():
                out = fn(c)
        finally:
            c.close()
        if self._logged:
            self._logged = False
            log.info("garmin guard: shared state available again")
        return out

    def _background(self, fn: Callable[[Any], Any]) -> None:
        """Run fn(conn) in the background thread (live path); a full queue drops it, and after close() nothing
        runs (the local copy stays in charge)."""
        with self._start_lock:
            if self._closed:
                return
            if self._thread is None or not self._thread.is_alive():
                self._jobs = queue_mod.Queue(maxsize=64)
                self._thread = threading.Thread(target=self._loop, name="garmin-guard-pg", daemon=True)
                self._thread.start()
        try:
            cast("queue_mod.Queue[Any]", self._jobs).put_nowait(fn)  # set with the thread, above
        except queue_mod.Full:
            pass

    def close(self, timeout: float = 5.0) -> None:
        """Stop the background thread (live path): the writes already queued run first, then the thread ends,
        waited for up to `timeout` seconds (it is a daemon thread, so one stuck on the database never holds the
        process). Later writes are dropped and the local copy stays in charge. Idempotent; never raises."""
        try:
            with self._start_lock:
                self._closed = True
                thread, jobs = self._thread, self._jobs
            if thread is None or jobs is None or not thread.is_alive():
                return
            jobs.put(_STOP, timeout=timeout)
            thread.join(timeout=timeout)
        except Exception:  # noqa: BLE001 - closing never fails the caller (a full queue, a join that timed out)
            pass

    def _loop(self) -> None:
        while True:
            fn = cast("queue_mod.Queue[Any]", self._jobs).get()  # set before this thread started
            if fn is _STOP:
                return
            try:
                self._run(fn)
            except Exception as exc:  # noqa: BLE001 - any DB failure: the copy stays in charge
                if not self._logged:
                    self._logged = True
                    log.warning(
                        "garmin guard: shared state unavailable (%s); live calls use this process's copy",
                        type(exc).__name__,
                    )

    def _do(self, fn: Callable[[Any], Any]) -> None:
        if self._live:
            self._background(fn)
        else:
            self._run(fn)

    def _pull(self, c: Any) -> State:
        """Copy the row's cooldown and live heartbeat into the local copy (the row is the truth)."""
        shared = _row_state(c.execute(_SQL_READ).fetchone())
        with self.local._lock:
            s = self.local.state
            s.cooldowns = dict(shared.cooldowns)
            if shared.last_live_at is not None and (s.last_live_at is None or shared.last_live_at > s.last_live_at):
                s.last_live_at = shared.last_live_at
        return shared

    def _refresh(self) -> None:
        if self._live:
            now = self._clock()
            if self._last_refresh is None or now - self._last_refresh >= REFRESH_S:
                self._last_refresh = now
                self._background(self._pull)
            return
        self._run(self._pull)

    # --- SharedState
    def migrate(self) -> None:
        import jobqueue

        def ddl(c: Any) -> None:
            c.execute(jobqueue.MIGRATE_LOCK)
            c.execute(GUARD_DDL)

        self._run(ddl)

    def get_cooldowns(self) -> Dict[str, float]:
        self._refresh()
        return self.local.get_cooldowns()

    def read_cooldowns(self) -> Dict[str, float]:
        """The row's cooldowns now, also with live=True: waits on Postgres and raises its errors (login_retry.py)."""
        now = self._clock()
        shared = self._run(lambda c: _row_state(c.execute(_SQL_READ).fetchone()))
        return {g: u for g, u in shared.cooldowns.items() if u > now}

    def get_cooldown(self) -> Tuple[Optional[float], Optional[str]]:
        self._refresh()
        return self.local.get_cooldown()

    def set_cooldown(self, until: float, group: str) -> None:
        self.local.set_cooldown(until, group)  # raises ValueError for another group
        self._do(lambda c: c.execute(_SQL_COOLDOWN[group], {"u": float(until), "g": group}))

    def clear_cooldown(self, group: str) -> None:
        if group not in _COLUMN:
            return
        self.local.clear_cooldown(group)
        self._do(lambda c: c.execute(_SQL_CLEAR[group], {"g": group}))

    def heartbeat_live(self, force: bool = False) -> None:
        """The live heartbeat; written to the row at most every LIVE_WRITE_S, unless `force` (the end of a live
        call, so the workers' quiet time counts from it)."""
        self.local.heartbeat_live()
        now = self._clock()
        if not force and self._last_live_write is not None and now - self._last_live_write < LIVE_WRITE_S:
            return
        self._last_live_write = now
        self._do(lambda c: c.execute(_SQL_LIVE, {"t": now}))

    def last_live(self) -> Optional[float]:
        self._refresh()
        return self.local.last_live()

    def record_outcome(self, at: float, group: str) -> None:
        """How a Garmin call ended (garmin_notices): "ok" or one of garmin_notices.GROUPS. A success reaches the
        row at most every OUTCOME_WRITE_S, unless the last outcome was a failure; a failure always does."""
        if group != "ok" and group not in garmin_notices.GROUPS:
            return
        was_failing = self.local.get_outcomes().failing
        self.local.record_outcome(at, group)
        t = float(at)
        if group == "ok":
            if not was_failing and self._last_ok_write is not None and t - self._last_ok_write < OUTCOME_WRITE_S:
                return
            self._last_ok_write = t
            self._do(lambda c: c.execute(_SQL_OK, {"t": t}))
        else:
            self._do(lambda c: c.execute(_SQL_FAIL, {"t": t, "g": group}))

    def _pull_outcomes(self, c: Any) -> garmin_notices.Outcomes:
        shared = outcomes_from_row(c.execute(_SQL_OUTCOMES_READ).fetchone())
        local = self.local.outcomes
        if shared.last_ok_at is not None:
            local.record("ok", shared.last_ok_at)
        if shared.last_fail_at is not None and shared.last_fail_group is not None:
            local.record(shared.last_fail_group, shared.last_fail_at)
        return shared

    def get_outcomes(self) -> garmin_notices.Outcomes:
        """The row's outcomes merged with this process's. Live: from the copy, refreshed in the background at
        most every REFRESH_S; a worker or a check reads the row (a database error is raised)."""
        if self._live:
            now = self._clock()
            if self._last_outcome_refresh is None or now - self._last_outcome_refresh >= REFRESH_S:
                self._last_outcome_refresh = now
                self._background(self._pull_outcomes)
            return self.local.get_outcomes()
        return garmin_notices.merge(self.local.get_outcomes(), self._run(self._pull_outcomes))

    def take_token_decision(self, now: Optional[float] = None) -> Decision:
        """decide() inside the row lock. A database error is raised (the guard refuses the worker)."""
        now = self._clock() if now is None else now
        own_live = self.local.last_live()

        def take(c: Any) -> Decision:
            state = _row_state(c.execute(_SQL_LOCK).fetchone())
            if own_live is not None and (state.last_live_at is None or own_live > state.last_live_at):
                state.last_live_at = own_live  # an app+worker process knows its own live calls first
            d = decide(state, now, self.tz, **self._limits)
            if d.ok:
                c.execute(_SQL_TAKE, {"t": state.last_token_at, "d": state.day_key, "n": state.day_count})
            return d

        return self._run(take)

    def take_token(self, now: Optional[float] = None) -> bool:
        return self.take_token_decision(now).ok
