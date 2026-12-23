"""The Garmin call guard: one rate-limit memory for every caller of Garmin.

Before this module, "stop for 15 minutes" after a Garmin rate limit was only
text for the model, and evals showed models retry anyway. The guard enforces
it in code, and with history search on it also keeps the background worker
(ROLE=worker) from competing with live tool calls:

- a cooldown, set by a rate_limited or login outcome from any caller:
  workers pause WORKER_PAUSE[group] (6 h, 24 h); live tool calls are refused
  for LIVE_PAUSE[group] after it was set (15 minutes for a rate limit, the
  time the client text names; never for login, which a new login fixes and
  a refused call would only hide). Each group has its own slot: a login
  failure never ends or shortens a rate limit's block, and a rate limit never
  ends a login pause;
- live calls first: the MCP server writes a heartbeat when a live call
  starts, every HEARTBEAT_EVERY seconds while one runs (a background thread,
  with a shared state only) and when it ends, so a worker in any process
  takes no Garmin call while a live call runs or ran in the last LIVE_QUIET
  seconds;
- one token bucket for all workers (one call every 5 s, at most 300 a local
  day; at the cap the worker waits for the next 12:00 local) and a quiet
  window: workers call Garmin only from 12:00 to 22:00 local time;
- refresh_lock, around full mode's token refresh in each process
  (install_refresh_lock(); it also runs the hook that publishes the new
  token), an atomic, owner-only and fsynced write of the token file
  garminconnect saves after a refresh (install_atomic_token_dump()), and
  garminconnect's own retries turned off (install_no_retries(), which also
  says what the library may still send besides the one request of a call).
  Lock order: garminconnect 0.3.10 and later hold their own
  Client._token_lock around a refresh, so that lock is always taken BEFORE
  refresh_lock, never after (launch._refresh_app_token does the same).

Every outcome also goes to the owner's record (garmin_notices, GarminGuard.notices and outcomes()): the time
of the last success and of the last failure with its fixed group, for the setup page and the check command.

The state lives behind the SharedState protocol: MemoryState here (one
process; the default, and the only one with history search off), and the
Postgres one in garmin_guard_pg.py (several processes). The live path never
waits on the shared state for long and never fails because of it: a shared
state error falls back to the in-memory copy and logs one line (the error's
type name only). A worker, on a shared-state error, is refused (it must never
call Garmin without the shared bucket).

Standard library only; thread-safe; nothing here logs a value.
"""

from __future__ import annotations

import contextlib
import datetime
import functools
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Protocol, Tuple

import garmin_notices

log = logging.getLogger("garmin_ext.guard")

TOOL, WORKER = "tool", "worker"
CALLERS = (TOOL, WORKER)
# The outcome groups that start a cooldown (tool_errors' names).
RATE_LIMITED, LOGIN = "rate_limited", "login"
WORKER_PAUSE = {RATE_LIMITED: 6 * 3600, LOGIN: 24 * 3600}
LIVE_PAUSE = {RATE_LIMITED: 15 * 60, LOGIN: 0}
LIVE_HOLD_MAX = max(LIVE_PAUSE.values()) + 5 * 60  # a longer live hold is a broken row or clock (5 min: clocks differ)
LIVE_QUIET = 60  # seconds a worker waits after a live call
HEARTBEAT_EVERY = 20  # a running live call rewrites the heartbeat this often (well within LIVE_QUIET)
SHARED_READ_EVERY = 15  # the live path rereads the shared cooldown at most this often
BUCKET_SPACING = 5.0  # seconds between two worker calls, all workers together
BUCKET_DAILY_MAX = 300
QUIET_START_HOUR, QUIET_END_HOUR = 22, 12  # workers call Garmin only from 12:00 to 22:00 local
# GuardBlocked.group for the refusals that are no Garmin outcome.
COOLDOWN = "cooldown"
LIVE_BUSY = "live_busy"
BUCKET = "bucket"
QUIET_WINDOW = "quiet_window"
GUARD_UNAVAILABLE = "guard_unavailable"
DAILY_CAP = "daily_cap"
# The refusal reasons a state's take_token_decision() may give (garmin_guard_pg uses the same names).
TOKEN_REASONS = frozenset({COOLDOWN, LIVE_BUSY, BUCKET, QUIET_WINDOW, DAILY_CAP})


class GuardBlocked(Exception):
    """The guard refused a Garmin call. `group` is the cooldown's outcome group (rate_limited, login) or one of
    COOLDOWN, LIVE_BUSY, BUCKET, QUIET_WINDOW, DAILY_CAP, GUARD_UNAVAILABLE; `until` is the epoch second it may be tried
    again. The message is fixed text."""

    def __init__(self, group: str, until: float):
        self.group = group
        self.until = float(until)
        super().__init__(f"Garmin call refused by the call guard: {group}")


class TokenDecision(NamedTuple):
    """take_token_decision()'s answer: ok, the reason when not (one of TOKEN_REASONS) and the earliest epoch
    second a new try can succeed (None when ok)."""

    ok: bool
    reason: str
    retry_at: Optional[float]


class SharedState(Protocol):
    """Where the guard keeps what every process must see. A state should also offer get_cooldowns() -> {group:
    until}, one slot per group (garmin_guard_pg and MemoryState do); the guard prefers it, and falls back to
    get_cooldown()'s one pair for a state without it."""

    def get_cooldown(self) -> Tuple[Optional[float], Optional[str]]:
        """(until, group) of the cooldown that keeps workers out longest, or (None, None)."""

    def set_cooldown(self, until: float, group: str) -> None:
        """Start a cooldown of `group`; a later `until` already in that group's slot is kept (never shortened).
        Another group's slot is never touched."""

    def clear_cooldown(self, group: str) -> None:
        """End the cooldown of `group` only (a live call succeeded after a login cooldown)."""

    def heartbeat_live(self, force: bool = False) -> None:
        """Record that a live call runs now. `force` (the end of a live call): write it even when the state
        wrote one a moment ago; a state that never skips a write may ignore it."""

    def last_live(self) -> Optional[float]:
        """The epoch second of the last live heartbeat, or None."""

    def take_token(self, now: float) -> bool:
        """Take one worker call from the shared bucket; False when it is empty. A state may also offer
        take_token_decision(now) -> TokenDecision (or garmin_guard_pg.Decision); the guard prefers it, so a
        refusal carries its reason and retry time (the daily cap waits for the next window, not 5 s)."""


class MemoryState:
    """SharedState for one process (the default)."""

    def __init__(self, clock: Callable[[], float] = time.time, zone: Optional[datetime.tzinfo] = None) -> None:
        self._clock = clock
        self._zone = zone if zone is not None else datetime.timezone.utc
        self._lock = threading.Lock()
        self._cooldowns: Dict[str, float] = {}  # one slot per group: group -> until
        self._live: Optional[float] = None
        self._last_token: Optional[float] = None
        self._day: Optional[int] = None
        self._day_count = 0

    def get_cooldowns(self) -> Dict[str, float]:
        """{group: until} of every cooldown set (expired ones too; the guard compares with its clock)."""
        with self._lock:
            return dict(self._cooldowns)

    def get_cooldown(self) -> Tuple[Optional[float], Optional[str]]:
        return worker_cooldown(self.get_cooldowns())

    def set_cooldown(self, until: float, group: str) -> None:
        with self._lock:
            old = self._cooldowns.get(group)
            if old is None or until >= old:
                self._cooldowns[group] = float(until)

    def clear_cooldown(self, group: str) -> None:
        with self._lock:
            self._cooldowns.pop(group, None)

    def heartbeat_live(self, force: bool = False) -> None:
        with self._lock:
            self._live = self._clock()

    def last_live(self) -> Optional[float]:
        with self._lock:
            return self._live

    def take_token_decision(self, now: float) -> TokenDecision:
        with self._lock:
            day = datetime.datetime.fromtimestamp(now, self._zone).date().toordinal()  # the local day
            if day != self._day:
                self._day, self._day_count = day, 0
            if self._day_count >= BUCKET_DAILY_MAX:
                return TokenDecision(False, DAILY_CAP, next_window_start(now, self._zone))
            if self._last_token is not None and now - self._last_token < BUCKET_SPACING:
                return TokenDecision(False, BUCKET, self._last_token + BUCKET_SPACING)
            self._last_token = now
            self._day_count += 1
            return TokenDecision(True, "ok", None)

    def take_token(self, now: float) -> bool:
        return self.take_token_decision(now).ok


def worker_cooldown(cooldowns: Dict[str, float]) -> Tuple[Optional[float], Optional[str]]:
    """(until, group) of the slot that keeps workers out longest, or (None, None)."""
    if not cooldowns:
        return None, None
    group = max(cooldowns, key=lambda g: (cooldowns[g], g))
    return cooldowns[group], group


def read_cooldowns(state: Any) -> Dict[str, float]:
    """A state's {group: until}: get_cooldowns() when it has one, else its get_cooldown() pair (an older
    state with one slot)."""
    many = getattr(state, "get_cooldowns", None)
    if callable(many):
        return {str(g): float(u) for g, u in many().items() if u is not None}
    until, group = state.get_cooldown()
    return {} if until is None else {group or COOLDOWN: float(until)}


def _merge(*maps: Dict[str, float]) -> Dict[str, float]:
    """Slot by slot, the later until of each group."""
    out: Dict[str, float] = {}
    for m in maps:
        for group, until in m.items():
            if group not in out or until > out[group]:
                out[group] = until
    return out


def _zone(name: Optional[str]) -> datetime.tzinfo:
    if not name:
        return datetime.timezone.utc
    try:
        import zoneinfo

        return zoneinfo.ZoneInfo(name)
    except Exception:  # noqa: BLE001 - REPORT_TZ is checked at startup; UTC is the safe fallback here
        return datetime.timezone.utc


def next_window_start(now: float, zone: datetime.tzinfo) -> float:
    """The epoch second of the next QUIET_END_HOUR:00 local time at or after `now`."""
    local = datetime.datetime.fromtimestamp(now, zone)
    start = local.replace(hour=QUIET_END_HOUR, minute=0, second=0, microsecond=0)
    if start <= local:
        start += datetime.timedelta(days=1)
        start = start.replace(hour=QUIET_END_HOUR)  # a DST change keeps the wall-clock hour
    return start.timestamp()


def in_quiet_window(now: float, zone: datetime.tzinfo) -> bool:
    """True from 22:00 to 12:00 local time, when workers do not call Garmin."""
    hour = datetime.datetime.fromtimestamp(now, zone).hour
    return hour >= QUIET_START_HOUR or hour < QUIET_END_HOUR


class GarminGuard:
    """One per process. `state` (or `shared`) is the shared state (MemoryState when None); `zone` the IANA
    name for the workers' quiet window (default REPORT_TZ, else UTC); `clock` the epoch-seconds clock (tests
    pass a fake)."""

    def __init__(
        self,
        state: Optional[SharedState] = None,
        *,
        zone: Optional[str] = None,
        clock: Callable[[], float] = time.time,
        shared: Optional[SharedState] = None,
    ) -> None:
        if state is None:
            state = shared  # the keyword garmin_guard_pg's callers use
        if zone is None:
            import os

            zone = (os.environ.get("REPORT_TZ") or "").strip() or None
        self._clock = clock
        self._zone = _zone(zone)
        self._memory = MemoryState(clock, self._zone)
        self._state = state if state is not None else self._memory
        self._shared = state is not None and state is not self._memory
        self._lock = threading.Lock()
        self._live_in_flight = 0
        self._beat_wake = threading.Condition(self._lock)
        self._beat_thread: Optional[threading.Thread] = None
        self._shared_read_at: Optional[float] = None
        self._shared_cooldowns: Dict[str, float] = {}
        self._logged_shared_error = False
        self.refresh_lock = threading.Lock()
        # How the last Garmin calls ended, for the owner (garmin_notices): times and fixed group names only.
        self.notices = garmin_notices.Recorder(clock)

    # --- shared-state access ---------------------------------------------------------------------------

    def _shared_failed(self, exc: BaseException) -> None:
        with self._lock:
            first = not self._logged_shared_error
            self._logged_shared_error = True
        if first:
            log.warning(
                "call guard: the shared state failed (%s); live calls use this process's copy", type(exc).__name__
            )

    def _shared_ok(self) -> None:
        with self._lock:
            again = self._logged_shared_error
            self._logged_shared_error = False
        if again:
            log.info("call guard: the shared state works again")

    def _cooldowns_for_live(self, now: float) -> Dict[str, float]:
        """This process's slots merged with the shared ones (reread at most every SHARED_READ_EVERY s), the
        later until of each group."""
        local = self._memory.get_cooldowns()
        if not self._shared:
            return local
        with self._lock:
            fresh = self._shared_read_at is not None and now - self._shared_read_at < SHARED_READ_EVERY
            cached = self._shared_cooldowns
        if not fresh:
            try:
                cached = read_cooldowns(self._state)
            except Exception as exc:  # noqa: BLE001 - the live path never fails on the shared state
                self._shared_failed(exc)
            else:
                self._shared_ok()
            with self._lock:
                self._shared_read_at, self._shared_cooldowns = now, cached
        return _merge(local, cached)

    # --- the API callers use ---------------------------------------------------------------------------

    def before_call(self, caller: str) -> None:
        """Raise GuardBlocked when `caller` (TOOL or WORKER) may not call Garmin now. A worker that may call
        has taken one token from the shared bucket."""
        if caller not in CALLERS:
            raise ValueError("caller must be 'tool' or 'worker'")
        now = self._clock()
        if caller == TOOL:
            blocked = _live_block(self._cooldowns_for_live(now), now)
            if blocked is not None:
                self._note(garmin_notices.GUARD_PAUSE)
                raise GuardBlocked(blocked[1], blocked[0])
            return
        self._worker_check(now)

    def _worker_check(self, now: float) -> None:
        try:
            # The shared state is the truth for workers (the app may have ended a login cooldown there).
            until, group = worker_cooldown({g: u for g, u in read_cooldowns(self._state).items() if now < u})
            if until is not None:
                raise GuardBlocked(group or COOLDOWN, until)
            if in_quiet_window(now, self._zone):
                raise GuardBlocked(QUIET_WINDOW, next_window_start(now, self._zone))
            with self._lock:
                busy = self._live_in_flight > 0
            last = self._state.last_live()
            if busy or (last is not None and now - last < LIVE_QUIET):
                raise GuardBlocked(LIVE_BUSY, (now if busy or last is None else last) + LIVE_QUIET)
            self._take_token(now)
        except GuardBlocked:
            raise
        except Exception as exc:  # noqa: BLE001 - a worker never calls Garmin without the shared state
            log.warning("call guard: the shared state failed (%s); the worker waits", type(exc).__name__)
            raise GuardBlocked(GUARD_UNAVAILABLE, now + LIVE_QUIET) from None

    def _take_token(self, now: float) -> None:
        """One token from the state's bucket, or GuardBlocked with the state's reason and retry time."""
        decide = getattr(self._state, "take_token_decision", None)
        if not callable(decide):
            if not self._state.take_token(now):
                raise GuardBlocked(BUCKET, now + BUCKET_SPACING)
            return
        decision = decide(now)
        if decision.ok:
            return
        reason = decision.reason if decision.reason in TOKEN_REASONS else BUCKET
        retry_at = decision.retry_at
        if retry_at is None or retry_at <= now:
            retry_at = now + BUCKET_SPACING
        raise GuardBlocked(reason, retry_at)

    def after_outcome(self, caller: str, group: Optional[str]) -> None:
        """Record how a Garmin call ended: `group` is the tool_errors group, or None for success. A
        rate_limited or login outcome starts a cooldown here and in the shared state; a live success ends a
        login cooldown (the login works again). Never raises."""
        try:
            now = self._clock()
            if group in WORKER_PAUSE:
                until = now + WORKER_PAUSE[group]
                self._memory.set_cooldown(until, group)
                if self._shared:
                    try:
                        self._state.set_cooldown(until, group)
                    except Exception as exc:  # noqa: BLE001
                        self._shared_failed(exc)
                    with self._lock:
                        self._shared_read_at = None  # reread next time
                log.warning(
                    "call guard: Garmin %s from a %s call; workers pause %d h%s",
                    group,
                    caller if caller in CALLERS else "other",
                    WORKER_PAUSE[group] // 3600,
                    f", live calls {LIVE_PAUSE[group] // 60} min" if LIVE_PAUSE[group] else "",
                )
            elif group is None and caller == TOOL:
                # Only the login slot ends: a rate limit's block and pause stay.
                self._memory.clear_cooldown(LOGIN)
                if self._shared:
                    with self._lock:
                        cached_login = LOGIN in self._shared_cooldowns
                    clear = getattr(self._state, "clear_cooldown", None)
                    if cached_login and clear is not None:
                        try:
                            clear(LOGIN)
                        except Exception as exc:  # noqa: BLE001
                            self._shared_failed(exc)
                        with self._lock:
                            self._shared_read_at = None
        except Exception:  # noqa: BLE001 - bookkeeping never breaks a call
            pass
        self._note(group)

    def _note(self, group: Optional[str]) -> None:
        """Hand the outcome to the owner's record (garmin_notices) here and in the shared state. Never raises."""
        try:
            notice = garmin_notices.notice_group(group)
            if notice is None:
                return
            now = self._clock()
            self.notices.record(notice, now)
            record = getattr(self._state, "record_outcome", None) if self._shared else None
            if callable(record):
                try:
                    record(now, notice)
                except Exception as exc:  # noqa: BLE001
                    self._shared_failed(exc)
        except Exception:  # noqa: BLE001 - bookkeeping never breaks a call
            pass

    def outcomes(self) -> garmin_notices.Outcomes:
        """How the last Garmin calls ended: this process's record merged with the shared state's (the worker's
        calls too, with history search on). Never raises."""
        mine = self.notices.outcomes()
        read = getattr(self._state, "get_outcomes", None) if self._shared else None
        if not callable(read):
            return mine
        try:
            return garmin_notices.merge(mine, read())
        except Exception as exc:  # noqa: BLE001
            self._shared_failed(exc)
            return mine

    def _beat(self, force: bool = False) -> None:
        """Write the live heartbeat here and in the shared state (the shared state may skip a write it made a
        moment ago, unless `force`)."""
        self._memory.heartbeat_live()
        if not self._shared:
            return
        try:
            self._state.heartbeat_live(force=force)
        except Exception as exc:  # noqa: BLE001
            self._shared_failed(exc)

    def live_call_started(self) -> None:
        """A live tool call begins: counted and the heartbeat written; with a shared state a background
        thread rewrites it every HEARTBEAT_EVERY s while live calls run, so a worker in another process
        stays out of a long live call too."""
        thread = None
        with self._lock:
            self._live_in_flight += 1
            if self._shared and (self._beat_thread is None or not self._beat_thread.is_alive()):
                thread = self._beat_thread = threading.Thread(
                    target=self._beat_loop, name="garmin-guard-live", daemon=True
                )
        self._beat()
        if thread is not None:
            thread.start()

    def live_call_finished(self) -> None:
        """A live tool call ends: the heartbeat is written once more (forced), so the quiet time after it
        counts from its end in every process."""
        with self._lock:
            self._live_in_flight = max(0, self._live_in_flight - 1)
            self._beat_wake.notify_all()
        self._beat(force=True)

    def refresh_live(self) -> bool:
        """Rewrite the heartbeat when a live call runs now (the background thread's step; tests call it)."""
        with self._lock:
            running = self._live_in_flight > 0
        if running:
            self._beat()
        return running

    def _beat_loop(self) -> None:
        while True:
            with self._lock:
                if self._live_in_flight <= 0:
                    self._beat_thread = None
                    return
                self._beat_wake.wait(HEARTBEAT_EVERY)
                running = self._live_in_flight > 0
            if not running:
                continue
            try:
                self.refresh_live()
            except Exception:  # noqa: BLE001 - the heartbeat never breaks a live call
                pass

    def cooldown(self) -> Tuple[Optional[float], Optional[str]]:
        """(until, group) for status and metrics: the cooldown that refuses live calls now, else the one that
        keeps workers out longest (until is the workers' end), else (None, None)."""
        now = self._clock()
        cooldowns = self._cooldowns_for_live(now)
        blocked = _live_block(cooldowns, now)
        if blocked is not None:
            return cooldowns[blocked[1]], blocked[1]
        return worker_cooldown({g: u for g, u in cooldowns.items() if now < u})


def _live_block(cooldowns: Dict[str, float], now: float) -> Optional[Tuple[float, str]]:
    """(live_until, group) of the slot that refuses live calls longest at `now`, or None. A hold no server can have
    set (over LIVE_HOLD_MAX, not finite) counts for nothing: it would keep the tools and the login out for years."""
    best: Optional[Tuple[float, str]] = None
    for group, until in cooldowns.items():
        live_until = _live_until(until, group)
        if 0 < live_until - now <= LIVE_HOLD_MAX and (best is None or live_until > best[0]):
            best = (live_until, group)
    return best


def _live_until(until: Optional[float], group: Optional[str]) -> float:
    """When live calls may resume after a cooldown that keeps workers out until `until`: LIVE_PAUSE[group] after it
    was set (set time = until - WORKER_PAUSE[group]); an unknown group blocks until `until`."""
    if until is None:
        return 0.0
    return until - WORKER_PAUSE[group] + LIVE_PAUSE[group] if group in WORKER_PAUSE else until


# --- full mode's token refresh -------------------------------------------------------------------------


def _tag(fn: Any, **attributes: Any) -> None:
    """Set `attributes` on the wrapper function `fn` (the markers that make each install idempotent, and
    __wrapped__), which a function's static type does not declare."""
    for name, value in attributes.items():
        setattr(fn, name, value)


_INSTALLED_REFRESH: Dict[str, Any] = {}


def install_refresh_lock(lock: Any, on_refreshed: Optional[Callable[[object], None]] = None) -> bool:
    """Serialise garminconnect's token refresh (Client._refresh_session) in this process with `lock`, so two
    tool threads never refresh at once (garminconnect 0.3.10 and later also hold their own Client._token_lock
    around it, taken before `lock`: every other holder of `lock` must take _token_lock first too).
    `on_refreshed(client)` runs after each refresh (inside the lock;
    its errors are swallowed), for example to publish the new token for the worker. True when installed (or
    already installed), False when garminconnect or the method is missing. Idempotent."""
    try:
        from garminconnect import client as gc_client
    except Exception:  # noqa: BLE001 - key mode images or the stdlib leg
        return False
    cls = getattr(gc_client, "Client", None)
    original = getattr(cls, "_refresh_session", None) if cls is not None else None
    if cls is None or original is None:
        return False
    if getattr(original, "_coach_refresh_lock", False):
        _INSTALLED_REFRESH["on_refreshed"] = on_refreshed
        _INSTALLED_REFRESH["lock"] = lock
        return True
    _INSTALLED_REFRESH.update(lock=lock, on_refreshed=on_refreshed)

    def _refresh_session(self: Any, *args: Any, **kwargs: Any) -> Any:
        with _INSTALLED_REFRESH["lock"]:
            result = original(self, *args, **kwargs)
            hook = _INSTALLED_REFRESH.get("on_refreshed")
            if hook is not None:
                try:
                    hook(self)
                except Exception:  # noqa: BLE001
                    log.warning("call guard: the token-refresh hook failed")
            return result

    _tag(_refresh_session, _coach_refresh_lock=True, __wrapped__=original)
    cls._refresh_session = _refresh_session
    return True


# --- full mode's token file ----------------------------------------------------------------------------

TOKEN_FILE_NAME = "garmin_tokens.json"  # the name garminconnect gives the file inside a token folder
TOKEN_FILE_MODE = 0o600
TOKEN_FOLDER_MODE = 0o700


def token_file(path: Any) -> Path:
    """The file garminconnect's Client.dump(path) writes: `path` itself when it names a .json file that is not
    a folder, else <path>/garmin_tokens.json (the same rule as garminconnect)."""
    p = Path(path).expanduser()
    if p.is_dir() or not p.name.endswith(".json"):
        p = p / TOKEN_FILE_NAME
    return p


def write_private_atomic(path: Any, text: str) -> None:
    """Write `text` to `path` so a reader (or a restart after a kill) sees the old file or the new one, never
    a part: a temporary file in the same folder, mode 0600, flushed and fsynced, then os.replace(). The
    temporary file is removed when anything fails; the error propagates."""
    folder = os.path.dirname(os.fspath(path)) or "."
    new_fd, tmp = tempfile.mkstemp(dir=folder, prefix="." + os.path.basename(os.fspath(path)) + ".", suffix=".tmp")
    fd: Optional[int] = new_fd  # None once os.fdopen() owns it
    try:
        if hasattr(os, "fchmod"):  # Windows before Python 3.13 has none; mkstemp makes the file 0600 on POSIX
            os.fchmod(new_fd, TOKEN_FILE_MODE)
        with os.fdopen(new_fd, "w", encoding="utf-8") as handle:
            fd = None
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    # The rename itself survives a power loss only once the folder is synced; best effort.
    with contextlib.suppress(OSError):
        dir_fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)


# The one client whose dump() may still write the token file, once the setup page has written the tokens of
# a new login (setup_garmin): None means any client may. The process restarts seconds later; until then the
# client of the old login must not write its tokens back over the new file after a refresh.
_DUMP_OWNER: Dict[str, Any] = {"client": None, "warned": False}


def supersede_dumps(client: Any) -> Any:
    """From now on only `client` may write the token file through dump(); any other client's dump is
    skipped with one WARNING line. None lifts the rule. Returns the client that owned the dump before (None
    when nobody did), for a caller to put back when its own write failed. Callers hold the refresh lock."""
    previous = _DUMP_OWNER["client"]
    _DUMP_OWNER["client"] = client
    _DUMP_OWNER["warned"] = False
    return previous


def _superseded(client: Any) -> bool:
    owner = _DUMP_OWNER["client"]
    if owner is None or owner is client:
        return False
    if not _DUMP_OWNER["warned"]:
        _DUMP_OWNER["warned"] = True
        log.warning(
            "call guard: a Garmin token write of the old login was skipped; the setup page wrote a "
            "new login and the server restarts to load it"
        )
    return True


def install_atomic_token_dump() -> bool:
    """Make garminconnect's Client.dump(path) write the token file with write_private_atomic(), so a kill or a
    power cut in the middle of the write garminconnect makes after each token refresh cannot leave a cut file
    and force a new login (with MFA). What each garminconnect does by itself:
    - 0.3.2 writes with Path.write_text(): not atomic, the process umask's mode, no fsync;
    - 0.3.10 and later write a 0600 temporary file in a 0700 folder and rename it (atomic), take
      Client._token_lock while they serialise the tokens and refuse a token path with a symlink in it
      (client.token_file_path), but do not fsync.
    This wrapper keeps every one of those and adds the fsync: the file is resolved with garminconnect's
    token_file_path() when it has one (token_file() otherwise), the tokens are serialised under _token_lock
    when the client has one (an RLock: garminconnect calls dump() from inside its refresh, which already holds
    it), the folder is made 0700, and the file is written 0600 through a temporary file with an unpredictable
    name, opened O_EXCL. A failed write is one WARNING line with the error's class name (garminconnect
    swallows the error after a refresh), and the error still propagates. After the setup page wrote a new
    login's tokens, the dump of any other client is skipped (supersede_dumps). True when installed (or already
    installed), False when garminconnect, Client.dump or Client.dumps is missing. Idempotent."""
    try:
        from garminconnect import client as gc_client
    except Exception:  # noqa: BLE001 - key mode images or the stdlib leg
        return False
    cls = getattr(gc_client, "Client", None)
    original = getattr(cls, "dump", None) if cls is not None else None
    if cls is None or original is None or not callable(getattr(cls, "dumps", None)):
        return False
    if getattr(original, "_coach_atomic_dump", False):
        return True
    library_file = getattr(gc_client, "token_file_path", None)
    resolve = library_file if callable(library_file) else token_file

    def dump(self: Any, path: Any) -> None:
        if _superseded(self):
            return
        try:
            target = resolve(path)  # garminconnect's: ValueError for a symlinked token path
            lock = getattr(self, "_token_lock", None)
            if lock is not None:
                with lock:
                    text = self.dumps()
            else:
                text = self.dumps()
            target.parent.mkdir(mode=TOKEN_FOLDER_MODE, parents=True, exist_ok=True)
            # mkdir's mode is cut by the umask and does nothing for a folder that exists.
            with contextlib.suppress(OSError):
                target.parent.chmod(TOKEN_FOLDER_MODE)
            write_private_atomic(target, text)
        except Exception as exc:
            # garminconnect swallows a failed write after a refresh: without this line a token that is never
            # saved (a symlinked token folder, a full disk) shows only as a new login after the next restart.
            log.warning("call guard: the Garmin token file was not written (%s)", type(exc).__name__)
            raise

    _tag(dump, _coach_atomic_dump=True, __wrapped__=original)
    dump.__doc__ = original.__doc__
    cls.dump = dump
    return True


# --- full mode's library retries -------------------------------------------------------------------------

_SEND = threading.local()  # .state: the _run_request call in hand; .scope: the profile load in hand
_NAME_WARNED = {"done": False}
PROFILE_LOADERS = ("_load_social_profile", "_load_profile_and_settings")


def _wrapped_with(fn: Any, flag: str) -> bool:
    """True when `fn` or a function it wraps (__wrapped__) carries the attribute `flag`."""
    for _ in range(8):
        if fn is None:
            return False
        if getattr(fn, flag, False):
            return True
        fn = getattr(fn, "__wrapped__", None)
    return False


def _one_send(session: Any) -> None:
    """Wrap `session.request` (this one session object) so that, inside one Client._run_request call, a
    second send that would be byte-for-byte the first one's request is not sent: the first answer is given
    again. garminconnect re-sends a request once after a 401, after trying a token refresh; when the refresh
    changed nothing (it failed, which the library swallows) the re-send carries the same rejected token and
    can only be answered 401 again. A re-send with new headers (the refresh worked) goes out. Inside a profile
    load (PROFILE_LOADERS) the same holds for a repeated request to the same URL, see install_no_retries()."""
    inner = session.request
    if getattr(inner, "_coach_one_send", False):
        return

    def request(method: Any, url: Any, *args: Any, **kwargs: Any) -> Any:
        state = getattr(_SEND, "state", None)
        if state is None:
            return inner(method, url, *args, **kwargs)
        headers = kwargs.get("headers")
        sent = dict(headers) if isinstance(headers, dict) else None
        first = state.get("first")
        if first is not None and first[0] == sent:
            return first[1]
        key = (str(method).upper(), url)
        scope = getattr(_SEND, "scope", None)
        if first is None and scope is not None and key in scope and scope[key][0] == sent:
            return scope[key][1]
        response = inner(method, url, *args, **kwargs)
        if first is None:
            state["first"] = (sent, response)
        if scope is not None:
            scope[key] = (sent, response)
        return response

    _tag(request, _coach_one_send=True)
    session.request = request


STALE_AFTER_S = 60.0  # an API session idle this long gets new connections for its next call
_POOL_LOCK = threading.Lock()
_POOL_USE: Dict[int, List[float]] = {}  # id(session) -> [calls in flight, monotonic time of the last use]
_pool_clock = time.monotonic


def _fresh_pool_enter(session: Any) -> None:
    """Before a call on `session`: when no other call is using it and it has been idle for STALE_AFTER_S,
    close its pooled connections, so the call opens a new one. garminconnect keeps one session for every API
    call and relies on its own retries to get past a keep-alive connection the other side dropped while the
    process was idle; with those retries off (install_no_retries()) such a call would wait out the read
    timeout and fail. Closing sends nothing: the session opens a connection again when it needs one."""
    now = _pool_clock()
    with _POOL_LOCK:
        use = _POOL_USE.setdefault(id(session), [0, now])
        stale = use[0] == 0 and now - use[1] >= STALE_AFTER_S
        use[0] += 1
        use[1] = now
        if stale:
            try:
                session.close()
            except Exception:  # a session that cannot close keeps the library's behaviour
                log.debug("garmin guard: the idle API session did not close", exc_info=True)


def _fresh_pool_exit(session: Any) -> None:
    with _POOL_LOCK:
        use = _POOL_USE.get(id(session))
        if use is not None:
            use[0] = max(0, use[0] - 1)
            use[1] = _pool_clock()


def _install_one_send(gc_client: Any) -> bool:
    """Client._run_request with _one_send() on the client's API session (set on Client itself, like the path
    guard; either order). False when the library has no such method."""
    cls = getattr(gc_client, "Client", None)
    original = getattr(cls, "_run_request", None) if cls is not None else None
    if cls is None or original is None:
        return False
    if _wrapped_with(original, "_coach_one_send"):
        return True

    @functools.wraps(original)
    def _run_request(self: Any, *args: Any, **kwargs: Any) -> Any:
        session = getattr(self, "_api_session", None)
        if session is not None:
            try:
                _one_send(session)
            except Exception:  # noqa: BLE001 - a session that takes no attribute keeps the library's behaviour
                pass
            _fresh_pool_enter(session)
        previous = getattr(_SEND, "state", None)
        _SEND.state = {}
        try:
            return original(self, *args, **kwargs)
        finally:
            _SEND.state = previous
            if session is not None:
                _fresh_pool_exit(session)

    _tag(_run_request, _coach_one_send=True)
    cls._run_request = _run_request
    return True


def warn_display_name(name: Any) -> None:
    """One WARNING per process when the signed-in display name cannot be put into a Garmin request path
    (garmin_paths.display_name_problem). It says what is wrong with the name, never the name."""
    try:
        import garmin_paths

        problem = garmin_paths.display_name_problem(name)
    except Exception:  # noqa: BLE001 - a warning never breaks a login
        return
    if problem and not _NAME_WARNED["done"]:
        _NAME_WARNED["done"] = True
        log.warning(
            "garmin path guard: this Garmin account's display name holds %s, which a request path may "
            "not hold: every tool that reads by display name (the daily summary, sleep, personal "
            'records and others) answers "Invalid input". Change the display name in Garmin '
            "Connect (Settings, Profile), then restart the server",
            problem,
        )


def _install_one_profile_attempt(garminconnect: Any) -> bool:
    """Bound garminconnect's profile loads (Garmin._load_social_profile and _load_profile_and_settings: the
    login, and the reload behind a missing display name) to one request per URL. Each has a loop of three
    tries with a second's sleep between them. Inside a load, garminconnect.api.base._profile_fetch_error is
    told every try is the final one, so a failed request raises at once; and a try that would repeat a request
    already answered (an answer without a usable display name) gets that answer again instead of a new
    request (_one_send), so the library still falls back to the username exactly as it does after three
    answers. False when the library has no such loaders (0.3.2)."""
    try:
        from garminconnect.api import base
    except Exception:  # noqa: BLE001 - 0.3.2 has no api package: nothing loops there
        return False
    cls = getattr(garminconnect, "Garmin", None)
    judge = getattr(base, "_profile_fetch_error", None)
    if cls is None or not callable(judge) or not all(callable(getattr(cls, name, None)) for name in PROFILE_LOADERS):
        return False
    if not getattr(judge, "_coach_one_attempt", False):

        @functools.wraps(judge)
        def _profile_fetch_error(exc: Any, what: Any, final: Any) -> Any:
            return judge(exc, what, final or getattr(_SEND, "scope", None) is not None)

        _tag(_profile_fetch_error, _coach_one_attempt=True)
        base._profile_fetch_error = _profile_fetch_error
    for name in PROFILE_LOADERS:
        original = getattr(cls, name)
        if _wrapped_with(original, "_coach_one_attempt"):
            continue

        def loader(self: Any, *args: Any, _original: Any = original, **kwargs: Any) -> Any:
            outer = getattr(_SEND, "scope", None)
            if outer is None:
                _SEND.scope = {}
            try:
                return _original(self, *args, **kwargs)
            finally:
                if outer is None:
                    _SEND.scope = None
                    warn_display_name(getattr(self, "display_name", None))

        functools.update_wrapper(loader, original)
        _tag(loader, _coach_one_attempt=True)
        setattr(cls, name, loader)
    return True


def check_retry_hooks() -> None:
    """RuntimeError unless the installed garminconnect still has what install_no_retries() bounds, where it
    is expected: Garmin's `retry_attempts`, read by the decorator around connectapi and download; the two
    profile loaders, which judge a failed try with api.base._profile_fetch_error(exc, what, final); and
    Client._run_request sending through `self._api_session`. launch.patch() and worker_garmin.selfcheck()
    run it at build time, so a library that moved a retry loop fails the image build instead of sending more
    than the guard counts. No network."""
    import inspect

    problem = "launch: garminconnect changed where it retries a request ({what}); garmin_guard.install_no_retries() needs a look"
    try:
        import garminconnect
        from garminconnect import client as gc_client
        from garminconnect.api import _common, base

        judge = inspect.unwrap(base._profile_fetch_error)
        if list(inspect.signature(judge).parameters) != ["exc", "what", "final"]:
            raise RuntimeError(problem.format(what="_profile_fetch_error's arguments"))
        for name in PROFILE_LOADERS:
            source = inspect.getsource(inspect.unwrap(getattr(garminconnect.Garmin, name)))
            if name == "_load_social_profile" and "_profile_fetch_error(" not in source:
                raise RuntimeError(problem.format(what=name))
        if 'getattr(self, "retry_attempts", 0)' not in inspect.getsource(_common._handle_api_errors):
            raise RuntimeError(problem.format(what="retry_attempts"))
        send = inspect.getsource(inspect.unwrap(gc_client.Client._run_request))
        if "self._api_session" not in send or send.count(".request(") != 2:
            raise RuntimeError(problem.format(what="Client._run_request"))
    except RuntimeError:
        raise
    except Exception as exc:  # a missing name or unreadable source is the same finding
        raise RuntimeError(problem.format(what=type(exc).__name__)) from exc


def install_no_retries() -> bool:
    """Turn off garminconnect's own retries on every Garmin built in this process from now on.

    This server decides about another try itself: the call guard counts one tool call as one Garmin call and
    holds the back-off and the 429 pause, and a silent retry would send several requests for one call to an
    account Garmin is already slowing down, and add many seconds to a tool answer. Three places retry in
    garminconnect 0.3.3 and later, and each is bounded here:

    - Garmin.connectapi and Garmin.download retry a 5xx answer or a network error up to `retry_attempts`
      times (3 by default, with a backoff of up to 10 s each). `retry_attempts` is a constructor argument read
      on every call, and upstream builds the client itself, so Garmin.__init__ is wrapped to set it to 0 after
      the original ran (whatever the caller passed). On 0.3.2 nothing reads the attribute.
    - The profile loads (the login's, and the reload a call makes when the client has no display name) try
      three times with a second between tries: bounded to one request per URL (_install_one_profile_attempt).
      A login with stored tokens is therefore two requests, the social profile and the user settings.
    - Client._run_request re-sends a request once after a 401, after trying a token refresh. A re-send that
      would carry the same headers as the rejected request is not sent (_one_send).

    What remains, on purpose: after a 401 whose token refresh WORKED, the request goes out a second time with
    the new token (the refresh is one more request, to Garmin's sign-in service): one tool call is then three
    requests, once per token lifetime. Nothing is ever sent twice with the same token, so no write is sent
    twice. The login strategies (a login with a password) have no retry loop of their own and are not
    touched. True when the constructor wrapper is installed (or already was), False when garminconnect is
    missing. Idempotent."""
    try:
        import garminconnect
    except Exception:  # noqa: BLE001 - key mode images or the stdlib leg
        return False
    cls = getattr(garminconnect, "Garmin", None)
    original = getattr(cls, "__init__", None) if cls is not None else None
    if cls is None or original is None:
        return False
    try:
        import importlib

        _install_one_send(importlib.import_module(garminconnect.__name__ + ".client"))
        _install_one_profile_attempt(garminconnect)
    except ImportError:
        pass  # a library without a client module has neither loop
    except Exception as exc:  # noqa: BLE001 - check_retry_hooks() is what fails a build for a moved loop
        log.warning("call guard: garminconnect's profile and 401 re-sends were not bounded (%s)", type(exc).__name__)
    if getattr(original, "_coach_no_retries", False):
        return True

    @functools.wraps(original)
    def __init__(self: Any, *args: Any, **kwargs: Any) -> None:
        original(self, *args, **kwargs)
        self.retry_attempts = 0

    _tag(__init__, _coach_no_retries=True)
    cls.__init__ = __init__
    return True
