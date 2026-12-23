"""The Garmin login the setup page runs (full mode), and the limits that protect the Garmin account.

Standard library only (no Starlette, no garminconnect import): setup_page.py
calls it from a worker thread, launch.py gives it the function that builds the
garminconnect client. So the rules are testable anywhere, with a fake client.

One GarminLogin per server:

    submit_password()  step 1: email and password. Garmin either accepts them
                       (the tokens are written), asks for an MFA code (the
                       half-finished login is kept here, in memory) or refuses.
    submit_code()      step 2: the MFA code, on the same client object.
    cancel()           drop the half-finished login of a session.

What it guarantees:

- One login at a time. The lock is taken and released inside the calling
  thread, so it is held until the Garmin call really ended, even when the HTTP
  request that started it gave up waiting. A second submit meanwhile is
  answered BUSY without a Garmin call.
- The owner secret never reaches Garmin: a password equal to it, the user name
  "owner" and an email without "@" are refused before any Garmin call and
  count nothing (a password manager can fill the owner secret into the Garmin
  form).
- A per-server cap, kept in the sign-in database so a restart does not reset
  it: LOGIN_CAPS password submits (one submit can cost up to five Garmin
  logins: garminconnect tries five strategies when Garmin is blocking),
  MFA_TRIES codes per login, and after a Garmin rate limit no login at all for
  STOP_FIRST seconds (STOP_SECOND after a second one within 24 hours).
- Working tokens are never replaced by a failed login: the token file is
  written only after Garmin accepted the login, through garminconnect's dump
  (atomic and 0600 with garmin_guard's wrapper), under the client's own token
  lock and then the call guard's refresh lock (the one lock order every path
  here uses). From then on the dump of any other client in this process is
  refused (garmin_guard.supersede_dumps), so the old login cannot write its
  tokens back before the restart.
- The half-finished login (garminconnect's client object, which holds
  Garmin's SSO session cookies) lives in memory only, at most one per server,
  for MFA_TTL seconds: a timer drops it then, whether or not another request
  comes. The email and password are dropped from it right after step 1 (the
  code step needs neither). Nothing of it is written to disk, a page or a log.
- Nothing here logs or returns the email, the password, the code or an
  exception's text (a library message can quote the email or a URL): the log
  gets the exception's class name, the page one of the fixed texts below.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import secrets
import stat
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, List, Optional, Protocol, Tuple

import garmin_guard
import tool_errors

log = logging.getLogger("garmin_ext.setup")

KIND_LOGIN = "garmin_login"  # setup_attempts.kind: one password submit that reached Garmin
KIND_KEY = "garmin_key"  # ... one Personal API key check (setup_page's key form)
OUT_SUBMIT = "submit"  # setup_attempts.outcome
OUT_RATE_LIMITED = "rate_limited"  # ... Garmin answered with its rate limit: logins stop for a while

LOGIN_CAPS: Tuple[Tuple[float, int], ...] = ((900.0, 3), (86400.0, 6))  # (window seconds, password submits)
KEY_CAPS: Tuple[Tuple[float, int], ...] = ((900.0, 5), (86400.0, 12))  # (window seconds, key checks)
MFA_TRIES = 3
MFA_TTL = 600.0
STOP_FIRST = 3600.0  # no page login for an hour after a Garmin rate limit
STOP_SECOND = 86400.0  # ... for a day after a second one within 24 hours
EMAIL_MAX, PASSWORD_MAX, CODE_MAX = 254, 256, 12
OWNER_NAME = "owner"  # the user name the owner-secret forms file the secret under

DONE, NEEDS_MFA, REFUSED, BUSY, CLOSED, CAPPED, FAILED, NO_LOGIN = (
    "done",
    "needs_mfa",
    "refused",
    "busy",
    "closed",
    "capped",
    "failed",
    "no_login",
)

TEXT_OWNER_SECRET = "This looks like the owner secret, not your Garmin password. Nothing was sent to Garmin."
TEXT_BAD_INPUT = "Type your Garmin email address and your Garmin password. Nothing was sent to Garmin."
TEXT_BUSY = "A Garmin login is already running. Reload this page in a minute."
TEXT_BUSY_OTHER = (
    "Another setup session started a Garmin login and has not typed its code yet. Nothing was sent "
    "to Garmin. That login ends ten minutes after its password; then log in with the form below. "
    "To end it now, press Sign out everywhere and sign in again."
)
TEXT_RETRYING = (
    "Garmin did not answer when the server started. The stored login is kept and the server tries again by itself, so "
    "you need not log in again. Reload this page in a few minutes."
)
TEXT_BLOCKED = (
    "Garmin refused the server's request when it started, which can be a block of the server's address. The stored "
    "login is kept and the server tries again by itself. If this lasts longer than a day, log in again below."
)
TEXT_CLOSED = (
    "Garmin is limiting logins for this account. This page is closed for Garmin logins until {when}. "
    "More tries now make the limit longer."
)
TEXT_CAPPED = (
    "Too many Garmin login tries from this page. To protect your Garmin account, the next one is possible at {when}."
)
TEXT_WRONG_PASSWORD = "Garmin did not accept this email and password."
TEXT_WRONG_CODE = "Garmin did not accept this code. Tries left: {left}."
TEXT_NO_TRIES = "Garmin did not accept this code. Start again with your email and password."
TEXT_BAD_CODE = "Type the code from your Garmin email or authenticator app: digits only."
TEXT_NO_LOGIN = "There is no Garmin login waiting for a code: it took longer than ten minutes. Start again."
TEXT_NO_ANSWER = "Garmin Connect did not answer. Try again in a few minutes."
TEXT_FAILED = "The login failed (ref {ref})."
TEXT_NOT_SAVED = "Garmin accepted the login, but the server could not save it (ref {ref}). The old login is unchanged."
TEXT_NEEDS_MFA = "Garmin sent you a code. Type it below."
TEXT_DONE = "Garmin connected."


class Attempts(Protocol):
    """What the cap needs from auth_store.AuthStore."""

    def add_setup_attempt(self, kind: str, outcome: str) -> None: ...

    def setup_attempt_times(self, kind: str, since: float, outcome: Optional[str] = None) -> List[float]: ...


@dataclass(frozen=True)
class Outcome:
    """How a step ended: `kind` is one of the names above, `text` the fixed line for the page, `codes_left`
    the MFA tries that remain (NEEDS_MFA), `until` when the page opens again (CLOSED, CAPPED; epoch seconds)."""

    kind: str
    text: str = ""
    codes_left: int = 0
    until: Optional[float] = None


@dataclass
class _Pending:
    session: str
    garmin: Any
    state: Any
    created_at: float
    codes_left: int
    timer: Any = None  # the threading.Timer that drops it after MFA_TTL


def when_text(epoch: float) -> str:
    """A UTC time for a page line: 'HH:MM UTC on D Month'."""
    t = time.gmtime(epoch)
    return f"{t.tm_hour:02d}:{t.tm_min:02d} UTC on {t.tm_mday} {time.strftime('%B', t)}"


def closed_until(attempts: Attempts, now: float) -> Optional[float]:
    """When the Garmin rate-limit stop ends, or None when page logins are open: STOP_FIRST after a rate
    limit, STOP_SECOND after the latest of two or more within 24 hours. Shared by the login and the key
    check: both hit the same Garmin account from the same address."""
    times = attempts.setup_attempt_times(KIND_LOGIN, now - STOP_SECOND, OUT_RATE_LIMITED)
    if not times:
        return None
    until = times[-1] + (STOP_SECOND if len(times) >= 2 else STOP_FIRST)
    return until if until > now else None


def rate_limited(
    attempts: Attempts, now: float, on_rate_limit: Optional[Callable[[], None]] = None, what: str = "Garmin rate limit"
) -> Outcome:
    """Garmin answered a login or a key check with its rate limit: record it (closed_until starts the stop),
    run `on_rate_limit` (the call guard's cooldown) and return the CLOSED outcome."""
    attempts.add_setup_attempt(KIND_LOGIN, OUT_RATE_LIMITED)
    until = closed_until(attempts, now) or now + STOP_FIRST
    log.warning("setup: %s; page logins closed until %s", what, when_text(until))
    if on_rate_limit is not None:
        with contextlib.suppress(Exception):
            on_rate_limit()
    return Outcome(CLOSED, TEXT_CLOSED.format(when=when_text(until)), until=until)


def cap_until(attempts: Attempts, kind: str, caps: Tuple[Tuple[float, int], ...], now: float) -> Optional[float]:
    """When the next attempt of `kind` is allowed, or None when one is allowed now."""
    latest: Optional[float] = None
    for window, limit in caps:
        times = attempts.setup_attempt_times(kind, now - window, OUT_SUBMIT)
        if len(times) >= limit:
            free_at = times[len(times) - limit] + window
            latest = free_at if latest is None else max(latest, free_at)
    return latest


def _names(exc: BaseException) -> Tuple[str, ...]:
    return tuple(cls.__name__ for cls in type(exc).__mro__)


# A 429 on its own ("HTTP 429", "returned 429", "429 in JSON body"), not digits inside an id or an address.
_STATUS_429 = re.compile(r"\b429\b", re.ASCII)


def classify(exc: BaseException) -> str:
    """'rate_limited', 'credentials', 'no_answer' or 'other' for an exception of the login, from its class
    names only (garminconnect is not imported here). A connection error whose text names a 429
    (_STATUS_429) counts as a rate limit: garminconnect raises one when only some of its strategies were
    rate limited. The text is read for that and never kept."""
    names = _names(exc)
    if "GarminConnectTooManyRequestsError" in names:
        return "rate_limited"
    if "GarminConnectAuthenticationError" in names:
        return "credentials"
    if "GarminConnectConnectionError" in names:
        try:
            limited = _STATUS_429.search(str(exc)) is not None
        except Exception:  # noqa: BLE001 - a broken __str__ decides nothing
            limited = False
        return "rate_limited" if limited else "no_answer"
    if isinstance(exc, (OSError, TimeoutError)) or any(
        name.endswith(("ConnectionError", "Timeout", "TimeoutError")) for name in names
    ):
        return "no_answer"
    return "other"


def tokens_present(token_path: str) -> bool:
    """True when the token folder holds anything (entrypoint.sh's has_tokens), or the token file exists."""
    try:
        if os.path.isdir(token_path):
            with os.scandir(token_path) as entries:
                return any(True for _ in entries)
        return os.path.exists(token_path)
    except OSError:
        return False


def login_status(present: bool, state: str) -> Tuple[str, str]:
    """(CSS class, text) of the dashboard's login line: `present` is tokens_present(), `state` login_retry's."""
    if not present:
        return "warn", "Garmin is not connected yet. Log in below."
    if state == "ready":
        return "ok", "Garmin is connected."
    if state == "retrying":
        return "warn", TEXT_RETRYING
    if state == "blocked":
        return "warn", TEXT_BLOCKED
    stored = "Garmin tokens are stored, but the server has not loaded a working login"
    return "warn", stored + (" yet (it is still starting)." if state == "pending" else ". Log in again below.")


def token_time(token_path: str) -> Optional[float]:
    """When the token file was last written (its mtime), or None without one. garminconnect rewrites it on
    every refresh, so this is the last refresh, not the login."""
    path = token_path
    if os.path.isdir(path) or not path.endswith(".json"):  # garminconnect's rule (garmin_guard.token_file)
        path = os.path.join(path, garmin_guard.TOKEN_FILE_NAME)
    try:
        return os.stat(path).st_mtime
    except OSError:
        return None


def _forget_credentials(garmin: Any) -> None:
    """Drop the email and password garminconnect's Garmin object keeps (Garmin.__init__ stores them; its own
    login() clears only the password, and only on success). The client's resume_login() needs neither."""
    for name in ("password", "username"):
        with contextlib.suppress(Exception):
            if getattr(garmin, name, None) is not None:
                setattr(garmin, name, None)


def _secure_token_dir(token_path: str) -> None:
    """The token folder 0700 and its files 0600 (upstream's token_utils.secure_token_dir), and no copy of an
    older login beside the new one: garmin-mcp-auth's garmin_tokens.base64 is deleted."""
    folder = token_path if os.path.isdir(token_path) else os.path.dirname(token_path)
    with contextlib.suppress(OSError):
        os.unlink(os.path.join(folder, "garmin_tokens.base64"))
    with contextlib.suppress(OSError):
        os.chmod(folder, 0o700)
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.is_file(follow_symlinks=False):
                    os.chmod(entry.path, stat.S_IRUSR | stat.S_IWUSR)


class GarminLogin:
    """The setup page's Garmin login. `make_client(email, password)` returns a garminconnect.Garmin (not
    logged in yet); `is_owner_secret(text)` is the constant-time compare with OWNER_SECRET; `refresh_lock`
    the call guard's; `on_tokens()` runs after new tokens were written (the restart), `on_rate_limit()`
    after Garmin's rate limit (the call guard's cooldown). `clock` gives epoch seconds."""

    def __init__(
        self,
        *,
        attempts: Attempts,
        token_path: str,
        make_client: Callable[[str, str], Any],
        is_owner_secret: Callable[[str], bool],
        refresh_lock: Any = None,
        on_tokens: Optional[Callable[[], None]] = None,
        on_rate_limit: Optional[Callable[[], None]] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._attempts = attempts
        self._token_path = token_path
        self._make_client = make_client
        self._is_owner_secret = is_owner_secret
        self._refresh_lock = refresh_lock
        self._on_tokens = on_tokens
        self._on_rate_limit = on_rate_limit
        self._clock = clock
        self._lock = threading.Lock()  # one Garmin step at a time; held until the thread ends
        self._state_lock = threading.Lock()  # guards _pending and _last
        self._pending: Optional[_Pending] = None
        self._last: Optional[Tuple[float, Outcome]] = None

    # --- state the page reads ------------------------------------------------------------------------

    @property
    def token_path(self) -> str:
        return self._token_path

    def running(self) -> bool:
        return self._lock.locked()

    def purge(self) -> None:
        """Drop a half-finished login older than MFA_TTL (called on every setup request; the login's timer
        does it without one)."""
        with self._state_lock:
            if self._pending is not None and self._clock() - self._pending.created_at >= MFA_TTL:
                self._drop_pending()

    def _drop_pending(self) -> None:
        """Under _state_lock."""
        pending, self._pending = self._pending, None
        if pending is not None and pending.timer is not None:
            pending.timer.cancel()

    def _expire(self, pending: _Pending) -> None:
        with self._state_lock:
            if self._pending is pending:
                self._drop_pending()

    def codes_left(self, session: str) -> Optional[int]:
        """The MFA tries left of the login this session started, or None when none is waiting."""
        self.purge()
        with self._state_lock:
            if self._pending is not None and self._pending.session == session:
                return self._pending.codes_left
        return None

    def cancel(self, session: Optional[str] = None) -> bool:
        """Drop the half-finished login of `session` (None: whoever started it). True when one was dropped."""
        with self._state_lock:
            if self._pending is not None and (session is None or self._pending.session == session):
                self._drop_pending()
                return True
        return False

    def closed_until(self) -> Optional[float]:
        return closed_until(self._attempts, self._clock())

    def last_outcome(self, max_age: float = MFA_TTL) -> Optional[Outcome]:
        """How the last step ended, while it is younger than `max_age`: for the dashboard, when the request
        that started the step gave up before it ended."""
        with self._state_lock:
            if self._last is not None and self._clock() - self._last[0] < max_age:
                return self._last[1]
        return None

    def _finish(self, outcome: Outcome) -> Outcome:
        with self._state_lock:
            self._last = (self._clock(), outcome)
        return outcome

    # --- step 1 ---------------------------------------------------------------------------------------

    def refusal(self, email: str, password: str) -> Optional[Outcome]:
        """The answer for input that must not reach Garmin, or None: the owner secret typed (or filled in
        by a password manager) as the password, the owner-secret form's user name, no email address."""
        if self._is_owner_secret(password) or email.strip().lower() == OWNER_NAME:
            return Outcome(REFUSED, TEXT_OWNER_SECRET)
        address = email.strip()
        if (
            "@" not in address
            or len(address) > EMAIL_MAX
            or not password
            or len(password) > PASSWORD_MAX
            or any(ch < " " or ch == "\x7f" for ch in address)
        ):
            return Outcome(REFUSED, TEXT_BAD_INPUT)
        return None

    def submit_password(self, session: str, email: str, password: str) -> Outcome:
        """Step 1. Blocking: call it from a worker thread. Never raises."""
        refused = self.refusal(email, password)
        if refused is not None:
            return refused
        if not self._lock.acquire(blocking=False):
            return Outcome(BUSY, TEXT_BUSY)
        try:
            self.purge()
            now = self._clock()
            with self._state_lock:
                if self._pending is not None and self._pending.session != session:
                    return Outcome(BUSY, TEXT_BUSY_OTHER)
            blocked = self._blocked(now)
            if blocked is not None:
                return blocked
            self.cancel(session)
            self._attempts.add_setup_attempt(KIND_LOGIN, OUT_SUBMIT)
            log.info("setup: Garmin login started")
            with tool_errors.secret_scope(email.strip(), password):
                return self._finish(self._password_step(session, email.strip(), password))
        except Exception as exc:  # noqa: BLE001 - one fixed page line; the class name only in the log
            return self._finish(self._unexpected(exc))
        finally:
            self._lock.release()

    def _blocked(self, now: float) -> Optional[Outcome]:
        until = closed_until(self._attempts, now)
        if until is not None:
            return Outcome(CLOSED, TEXT_CLOSED.format(when=when_text(until)), until=until)
        until = cap_until(self._attempts, KIND_LOGIN, LOGIN_CAPS, now)
        if until is not None:
            return Outcome(CAPPED, TEXT_CAPPED.format(when=when_text(until)), until=until)
        return None

    def _password_step(self, session: str, email: str, password: str) -> Outcome:
        garmin = None
        try:
            garmin = self._make_client(email, password)
            # On the client, not Garmin.login(): that one reads $GARMINTOKENS first and, when old tokens
            # load, returns without a password login (upstream's auth_cli does the same).
            result = garmin.client.login(email, password, return_on_mfa=True)
        except Exception as exc:  # noqa: BLE001 - mapped to a fixed text
            return self._failed(exc, TEXT_WRONG_PASSWORD)
        finally:
            _forget_credentials(garmin)
        status, state = (result[0], result[1]) if isinstance(result, tuple) and len(result) == 2 else (None, None)
        if status == "needs_mfa":
            pending = _Pending(session, garmin, state, self._clock(), MFA_TRIES)
            pending.timer = threading.Timer(MFA_TTL, self._expire, (pending,))
            pending.timer.daemon = True
            with self._state_lock:
                self._pending = pending
            pending.timer.start()
            log.info("setup: Garmin login needs an MFA code")
            return Outcome(NEEDS_MFA, TEXT_NEEDS_MFA, codes_left=MFA_TRIES)
        return self._save(garmin)

    # --- step 2 ---------------------------------------------------------------------------------------

    def submit_code(self, session: str, code: str) -> Outcome:
        """Step 2. Blocking: call it from a worker thread. Never raises."""
        code = "".join(code.split())
        if not self._lock.acquire(blocking=False):
            return Outcome(BUSY, TEXT_BUSY)
        try:
            self.purge()
            with self._state_lock:
                pending = self._pending if self._pending is not None and self._pending.session == session else None
            if pending is None:
                return Outcome(NO_LOGIN, TEXT_NO_LOGIN)
            if not code.isascii() or not code.isdigit() or len(code) > CODE_MAX:
                return Outcome(NEEDS_MFA, TEXT_BAD_CODE, codes_left=pending.codes_left)  # not sent, not counted
            until = closed_until(self._attempts, self._clock())
            if until is not None:
                self.cancel(session)
                return Outcome(CLOSED, TEXT_CLOSED.format(when=when_text(until)), until=until)
            with self._state_lock:
                pending.codes_left -= 1
                left = pending.codes_left
            return self._finish(self._code_step(session, pending, code, left))
        except Exception as exc:  # noqa: BLE001
            return self._finish(self._unexpected(exc))
        finally:
            self._lock.release()

    def _code_step(self, session: str, pending: _Pending, code: str, left: int) -> Outcome:
        try:
            # On the client, as step 1's client.login: Garmin.resume_login() also loads the profile after the
            # code was accepted, and a failure there would be taken for a wrong code while the good session
            # is lost (garminconnect clears its pending MFA state on success). _save checks the session.
            pending.garmin.client.resume_login(pending.state, code)
        except Exception as exc:  # noqa: BLE001 - mapped to a fixed text
            group = classify(exc)
            if group == "rate_limited" or left <= 0:
                self.cancel(session)
            if group == "rate_limited":
                return self._rate_limited()
            log.warning("setup: Garmin login failed at the MFA code (%s, %s)", group, type(exc).__name__)
            if left <= 0:
                return Outcome(FAILED, TEXT_NO_TRIES)
            text = TEXT_WRONG_CODE.format(left=left) if group == "credentials" else TEXT_NO_ANSWER
            return Outcome(NEEDS_MFA, text, codes_left=left)
        self.cancel(session)
        return self._save(pending.garmin)

    # --- the end of a login -----------------------------------------------------------------------------

    def _rate_limited(self) -> Outcome:
        return rate_limited(self._attempts, self._clock(), self._on_rate_limit)

    def _failed(self, exc: BaseException, credentials_text: str) -> Outcome:
        group = classify(exc)
        if group == "rate_limited":
            return self._rate_limited()
        if group == "other":
            return self._unexpected(exc)
        log.warning("setup: Garmin login failed (%s, %s)", group, type(exc).__name__)
        return Outcome(FAILED, credentials_text if group == "credentials" else TEXT_NO_ANSWER)

    def _unexpected(self, exc: BaseException, text: str = TEXT_FAILED) -> Outcome:
        ref = secrets.token_hex(4)
        log.warning("setup: Garmin login failed (other, %s, ref %s)", type(exc).__name__, ref)
        return Outcome(FAILED, text.format(ref=ref))

    def _save(self, garmin: Any) -> Outcome:
        """Write the tokens of a login Garmin accepted. Lock order: the client's _token_lock, then the call
        guard's refresh lock, as every other path that takes both."""
        client = getattr(garmin, "client", None)
        if client is None or getattr(client, "is_authenticated", True) is False:
            # return_on_mfa skips the profile load, so a blocked run can end without a session.
            log.warning("setup: Garmin login failed (no_answer, the login ended without a session)")
            return Outcome(FAILED, TEXT_NO_ANSWER)
        token_lock = getattr(client, "_token_lock", None)  # an RLock; garminconnect 0.3.2 has none
        refresh_lock = self._refresh_lock
        try:
            with token_lock if token_lock is not None else contextlib.nullcontext():
                with refresh_lock if refresh_lock is not None else contextlib.nullcontext():
                    previous = garmin_guard.supersede_dumps(client)
                    try:
                        client.dump(self._token_path)
                    except BaseException:
                        # Nothing new on disk: whoever owned the dump before owns it again (an earlier page
                        # login that wrote its tokens, or None, when the server's own login may still write).
                        garmin_guard.supersede_dumps(previous)
                        raise
            _secure_token_dir(self._token_path)
        except Exception as exc:  # noqa: BLE001
            return self._unexpected(exc, TEXT_NOT_SAVED)
        log.info("setup: Garmin login done; tokens written")
        if self._on_tokens is not None:
            try:
                self._on_tokens()
            except Exception as exc:  # noqa: BLE001 - the tokens are saved; a restart by hand still loads them
                log.warning("setup: the restart after the Garmin login could not be scheduled (%s)", type(exc).__name__)
        return Outcome(DONE, TEXT_DONE)
