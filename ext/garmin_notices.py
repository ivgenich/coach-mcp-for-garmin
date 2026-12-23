"""How the last Garmin calls ended, for the server owner (the setup page and `launch.py --garmin-status`).

The owner should learn that Garmin access fails before a tool breaks in a chat. The call guard
(garmin_guard.GarminGuard) hears every Garmin outcome of this process: each tool call, each worker call and
each refusal of its own. It hands them to a Recorder, which keeps three values:

- last_ok_at: the epoch second of the last call Garmin answered (a "no data" answer counts: Garmin answered);
- last_fail_at and last_fail_group: the last failure, as one of the fixed groups in GROUPS.

Nothing else: no tool name, no argument, no Garmin value, no id, email or token. Other outcomes (bad input,
an internal error) say nothing about Garmin access and are not recorded.

The app process also keeps the three values in a small JSON file (status_path()), so a check run in another
process (`launch.py --garmin-status`, scripts/setup.sh --check) and the next start see them. With history
search on, the guard's Postgres row holds them too (garmin_guard_pg), so the worker's calls count.

Standard library only; thread-safe; never raises to a caller that records.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import logging
import math
import os
import tempfile
import threading
import time
from typing import Any, Callable, List, Mapping, NamedTuple, Optional

log = logging.getLogger("garmin_ext.notices")

# The fixed failure groups (tool_errors' names for the first three; a test keeps them equal).
LOGIN, RATE_LIMITED, UNAVAILABLE, GUARD_PAUSE = "login", "rate_limited", "unavailable", "guard_pause"
GROUPS = (LOGIN, RATE_LIMITED, UNAVAILABLE, GUARD_PAUSE)
# tool_errors' no_data: Garmin answered, with nothing in it.
NO_DATA = "no_data"
GROUP_TEXT = {
    LOGIN: "Garmin login missing or expired",
    RATE_LIMITED: "Garmin rate limit",
    UNAVAILABLE: "Garmin Connect did not answer",
    GUARD_PAUSE: "calls paused by the server's call guard after a rate limit",
}
GROUP_FIX = {
    LOGIN: "Log in to Garmin again (full mode) or store a new key (key mode): docs/garmin-login.md.",
    RATE_LIMITED: "Wait: the server pauses its own calls and tries again later.",
    UNAVAILABLE: "Usually passes by itself; if it lasts, check that Garmin Connect works in a browser.",
    GUARD_PAUSE: "Wait: the pause ends by itself 15 minutes after the rate limit.",
}

FILE_NAME = "garmin-status.json"
FILE_VERSION = 1
LOCAL_FOLDER = os.path.join("~", ".local", "state", "coach-mcp-for-garmin")
DEFAULT_AUTH_DB = "/data/auth.sqlite"  # auth_config.DEFAULT_AUTH_DB (a test keeps them equal)
OK_WRITE_EVERY = 60.0  # a success rewrites the file at most this often (a failure always does)
FUTURE_SLACK = 86400.0  # a stored time further ahead than this is not believed
# The guard lets live calls through again this long after a rate limit (garmin_guard.LIVE_PAUSE; a test keeps
# them equal): a rate limit or guard pause older than this is no longer a reason to wait.
PAUSE_OVER_S = 15 * 60


class Outcomes(NamedTuple):
    """The three values; None where nothing was recorded."""

    last_ok_at: Optional[float] = None
    last_fail_at: Optional[float] = None
    last_fail_group: Optional[str] = None

    @property
    def failing(self) -> bool:
        """True when the last recorded outcome is a failure."""
        if self.last_fail_at is None:
            return False
        return self.last_ok_at is None or self.last_fail_at > self.last_ok_at

    def failing_now(self, now: float) -> bool:
        """True when the last outcome is a failure that still calls for action at `now`: a rate limit or a guard
        pause only for PAUSE_OVER_S after it (with no worker nothing may call Garmin after it for hours)."""
        if not self.failing or self.last_fail_at is None:
            return False
        if self.last_fail_group in (RATE_LIMITED, GUARD_PAUSE):
            return now - self.last_fail_at < PAUSE_OVER_S
        return True

    @property
    def empty(self) -> bool:
        return self.last_ok_at is None and self.last_fail_at is None


def notice_group(group: Optional[str]) -> Optional[str]:
    """What a tool_errors group (or GUARD_PAUSE) means here: "ok" for None (answered) and no_data, the group
    itself for login, rate_limited, unavailable and guard_pause, None for anything else (not about Garmin
    access)."""
    if group is None or group == NO_DATA:
        return "ok"
    if group in GROUPS:
        return group
    return None


def _time(value: Any, now: float) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0 or number > now + FUTURE_SLACK:
        return None
    return number


def clean(raw: Any, now: Optional[float] = None) -> Outcomes:
    """Outcomes from a mapping (the file, a database row): every value checked, anything odd dropped."""
    if not isinstance(raw, Mapping):
        return Outcomes()
    now = time.time() if now is None else now
    ok = _time(raw.get("last_ok_at"), now)
    fail = _time(raw.get("last_fail_at"), now)
    group = raw.get("last_fail_group")
    if fail is None or group not in GROUPS:
        fail, group = None, None
    return Outcomes(ok, fail, group)


def merge(*many: Optional[Outcomes]) -> Outcomes:
    """The latest success and the latest failure (with its group) of all of them."""
    ok: Optional[float] = None
    fail: Optional[float] = None
    group: Optional[str] = None
    for one in many:
        if one is None:
            continue
        if one.last_ok_at is not None and (ok is None or one.last_ok_at > ok):
            ok = one.last_ok_at
        if one.last_fail_at is not None and (fail is None or one.last_fail_at > fail):
            fail, group = one.last_fail_at, one.last_fail_group
    return Outcomes(ok, fail, group)


def status_path(environ: Mapping[str, str]) -> str:
    """Where the app keeps the file: beside the sign-in database (AUTH_DB, default /data/auth.sqlite, the
    image's volume) when that folder exists, else ~/.local/state/coach-mcp-for-garmin/ (a local run, stdio). The
    server and the check run in the same environment find the same file."""
    db = (environ.get("AUTH_DB") or "").strip() or DEFAULT_AUTH_DB
    folder = os.path.dirname(os.path.abspath(db))
    if not os.path.isdir(folder):
        folder = os.path.expanduser(LOCAL_FOLDER)
    return os.path.join(folder, FILE_NAME)


def load(path: str, now: Optional[float] = None) -> Outcomes:
    """The file's values, or empty Outcomes when it is missing or unreadable. Never raises."""
    try:
        with open(path, encoding="utf-8") as handle:
            raw = json.loads(handle.read(4096))
    except (OSError, ValueError):
        return Outcomes()
    return clean(raw, now)


def _write(path: str, outcomes: Outcomes) -> None:
    """The file, written whole (a temporary file renamed over it), owner-only."""
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, mode=0o700, exist_ok=True)
    text = json.dumps({"v": FILE_VERSION, **outcomes._asdict()}, sort_keys=True)
    new_fd, tmp = tempfile.mkstemp(dir=folder, prefix="." + FILE_NAME + ".", suffix=".tmp")
    fd: Optional[int] = new_fd  # None once os.fdopen() owns it
    try:
        if hasattr(os, "fchmod"):  # Windows before Python 3.13 has none; mkstemp makes the file 0600 on POSIX
            os.fchmod(new_fd, 0o600)
        with os.fdopen(new_fd, "w", encoding="utf-8") as handle:
            fd = None
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


class Recorder:
    """This process's three values, and the file when attach_file() named one (the app process)."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._outcomes = Outcomes()
        self._path: Optional[str] = None
        self._written_at: Optional[float] = None
        self._written_failing = False
        self._warned = False

    def attach_file(self, path: str) -> None:
        """Keep the values in `path` from now on; what it holds already (an earlier run) is read first."""
        with self._lock:
            self._path = path
            self._outcomes = merge(self._outcomes, load(path, self._clock()))
            self._written_at = None

    def outcomes(self) -> Outcomes:
        with self._lock:
            return self._outcomes

    def record(self, group: Optional[str], at: Optional[float] = None) -> None:
        """Record one outcome: "ok" or one of GROUPS (anything else is ignored). Never raises."""
        try:
            if group != "ok" and group not in GROUPS:
                return
            with self._lock:
                now = self._clock() if at is None else at
                old = self._outcomes
                if group == "ok":
                    self._outcomes = Outcomes(max(now, old.last_ok_at or 0.0), old.last_fail_at, old.last_fail_group)
                elif old.last_fail_at is None or now >= old.last_fail_at:
                    self._outcomes = Outcomes(old.last_ok_at, now, group)
                path, snapshot = self._path, self._outcomes
                due = path is not None and (
                    group != "ok"
                    or self._written_failing
                    or self._written_at is None
                    or now - self._written_at >= OK_WRITE_EVERY
                )
                if due:
                    self._written_at, self._written_failing = now, snapshot.failing
            if due and path is not None:
                self._save(path, snapshot)
        except Exception:  # noqa: BLE001 - bookkeeping never breaks a call
            pass

    def _save(self, path: str, snapshot: Outcomes) -> None:
        try:
            _write(path, snapshot)
        except Exception as exc:  # noqa: BLE001
            if not self._warned:
                self._warned = True
                log.warning("garmin status: the status file was not written (%s)", type(exc).__name__)


# --- /readyz ----------------------------------------------------------------------------------------------------

LOGIN_EXPIRED = {"garmin_login": "expired"}
LOGIN_RETRYING = {"garmin_login": "retrying"}


def login_expired(outcomes: Outcomes, since: float) -> bool:
    """True when the last recorded Garmin outcome is a login failure after `since` (this process's start). An
    older one, kept in the file, is no news: /readyz is "ready" only once a login worked at this start."""
    at = outcomes.last_fail_at
    return outcomes.failing and outcomes.last_fail_group == LOGIN and at is not None and at >= since


def install_readyz(
    outcomes: Callable[[], Outcomes],
    clock: Callable[[], float] = time.time,
    retrying: Callable[[], bool] = lambda: False,
) -> None:
    """Upstream's /readyz knows only the login at the start: add LOGIN_EXPIRED to its body once Garmin has refused
    the login since. The status code stays upstream's (200): a restart would not bring the login back. Anyone may
    read /readyz, so it says that and nothing else (no time, no other failure); upstream's own body already tells
    everyone "failed" when the same login is refused at a start. While the login at the start got no answer and is tried
    again (`retrying`, login_retry.py), the 503 "failed" says LOGIN_RETRYING too: nobody has to sign in. No Garmin call, and no wait for the database (the
    app's guard answers from its copy). Raises RuntimeError when upstream moved the function."""
    import garmin_mcp

    original = getattr(garmin_mcp, "_readiness", None)
    if not callable(original):
        raise RuntimeError("launch: upstream's _readiness() is gone; /readyz cannot say that the login expired")
    original = getattr(original, "_coach_original", original)  # installed twice: never wrapped twice
    since = clock()

    def readiness(pending_client: Any) -> Any:
        code, body = original(pending_client)
        with contextlib.suppress(Exception):  # a probe never fails for this
            if code == 200 and login_expired(outcomes(), since):
                return code, {**body, **LOGIN_EXPIRED}
            if code == 503 and body.get("status") == "failed" and retrying():
                return code, {**body, **LOGIN_RETRYING}
        return code, body

    readiness._coach_original = original  # type: ignore[attr-defined]
    garmin_mcp._readiness = readiness


def _when(epoch: float, now: float) -> str:
    stamp = datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    age = max(0, int(now - epoch))
    if age < 120:
        ago = "just now"
    elif age < 7200:
        ago = f"{age // 60} minutes ago"
    elif age < 172800:
        ago = f"{age // 3600} hours ago"
    else:
        ago = f"{age // 86400} days ago"
    return f"{stamp} ({ago})"


def lines(outcomes: Outcomes, now: Optional[float] = None) -> List[str]:
    """Plain lines for the owner: the last success, the last failure and its group, and what to do when the
    last outcome is a failure that still calls for action (Outcomes.failing_now). Only times and fixed texts."""
    now = time.time() if now is None else now
    if outcomes.empty:
        return ["No Garmin call recorded yet."]
    out = [
        "Last Garmin success: "
        + (_when(outcomes.last_ok_at, now) if outcomes.last_ok_at is not None else "none recorded")
    ]
    if outcomes.last_fail_at is not None and outcomes.last_fail_group in GROUP_TEXT:
        out.append(f"Last Garmin failure: {_when(outcomes.last_fail_at, now)}: {GROUP_TEXT[outcomes.last_fail_group]}")
    else:
        out.append("Last Garmin failure: none recorded")
    if outcomes.failing_now(now) and outcomes.last_fail_group in GROUP_FIX:
        out.append("The last Garmin call failed. " + GROUP_FIX[outcomes.last_fail_group])
    return out
