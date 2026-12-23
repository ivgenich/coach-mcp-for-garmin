"""Full mode's Garmin login at the start of the app, and its retry when Garmin did not answer.

Upstream logs in once, in a background thread, and never again (garmin_mcp.init_api and _PendingGarminClient): when
Garmin is unreachable in those seconds, every tool fails until somebody restarts the server, though the stored login
is good. install() makes that failure temporary:

- A login that Garmin did not answer (a network failure, a timeout, a 5xx) is tried again in the same process after
  30 s, then 60 s, 120 s and so on, at most every 15 minutes. One that Garmin rate-limited (429, 427) waits 15
  minutes, then 30, then 60, and starts the call guard's cooldown as a tool call's 429 does. Each pause is up to a
  fifth longer by chance, so that two servers with one login do not call together.
- A try sends at most one token refresh and the login's own two reads, and none while the call guard holds a rate
  limit. A tool call never starts one: until a try works, tools fail at once and send nothing.
- A login that Garmin refuses (401, 403), that is missing or that cannot be read is never tried again: only the owner
  can fix it. A later try never logs in with a password, also where upstream was given one.
- Every try reads the token file again, so it takes over a token that another process renewed. Once the setup page
  has written a new login the retry ends: that process is about to restart, and must not load or refresh the login.

Why in the process, and not an exit that entrypoint.sh's restart backoff handles: that backoff starts at 2 s and stops
the container after 8 quick exits, so an outage would send more logins, take /healthz and the setup page down, and
leave a server on a platform with a restart limit stopped for good.

Upstream keeps the hooks: init_api explains every failed login through token_utils.describe_token_failure(), which
raises NotReached here for a failure worth another try (before upstream prints "run garmin-mcp-auth", and before it
would log in with a password), and _PendingGarminClient holds the client or the error the tools see. check() fails
the image build when one of them moves. Key mode needs none of this: its client asks for a token at each call.
"""

from __future__ import annotations

import functools
import logging
import random
import threading
import time
from typing import Any, Callable, Dict, Iterator, Optional

import garmin_guard
import tool_errors

log = logging.getLogger("garmin_ext.login")

UNREACHABLE, RATE_LIMITED, REFUSED = "unreachable", "rate_limited", "refused"
# (the first pause, the longest one) in seconds; each further failure of the same kind doubles it.
PAUSES = {UNREACHABLE: (30.0, 900.0), RATE_LIMITED: (900.0, 3600.0)}
JITTER = 0.2
RETRYING = "retrying"  # login_state() while the retry runs

_TRY = threading.local()  # .refresh: this thread's login try in hand, and how its token refresh failed
_LOCK = threading.Lock()
_STATE: Dict[str, Any] = {"thread": None}


class NotReached(tool_errors.KnownFailure):
    """The login at the start got no answer from Garmin (`kind`: UNREACHABLE or RATE_LIMITED). Its text groups as
    "unavailable", also inside upstream's "Error ...: <text>" answers."""

    def __init__(self, kind: str = UNREACHABLE) -> None:
        super().__init__("Garmin Connect did not answer when this server started")
        self.kind = kind


class Refused(tool_errors.KnownFailure):
    """A later try ended the retry: Garmin refused the login, or a new one waits for a restart. Groups as "login"."""

    def __init__(self) -> None:
        super().__init__("Garmin login failed; sign in again and restart the server")


# --- what a failed login means --------------------------------------------------------------------------------


def _status_kind(status: int) -> str:
    if status in (427, 429):
        return RATE_LIMITED
    return REFUSED if 400 <= status < 500 and status != 408 else UNREACHABLE


def kind_of(error: BaseException, refresh: Optional[str] = None) -> str:
    """UNREACHABLE, RATE_LIMITED or REFUSED for a failed login. `refresh` is how the try's token refresh failed, if it
    did: garminconnect swallows that and goes on with the old token, so its 401 says nothing about the login unless
    the refresh was refused too. Reads the HTTP status of the answer the failure carries, else the exception types,
    never the words: a network error's text can hold "401" by chance."""
    chain = tool_errors._chain(error)
    status = tool_errors._response_status(chain)
    if status == 401 and refresh is not None:
        return refresh
    if status is not None:
        return _status_kind(status)
    if isinstance(error, FileNotFoundError):
        return REFUSED
    if any(isinstance(link, OSError) for link in chain):  # requests' and curl_cffi's errors are OSErrors
        return UNREACHABLE
    if tool_errors._named(error, "GarminConnectTooManyRequestsError"):
        return RATE_LIMITED
    if tool_errors._named(error, "GarminConnectConnectionError"):
        return UNREACHABLE
    return REFUSED


def _install_refresh_watch() -> None:
    """Inside a login try, garminconnect's token refresh (Client._di_token_post) goes out until one fails, then not
    again in that try: the library asks up to three times, before each request and after a 401."""
    from garminconnect.client import Client

    original = Client._di_token_post
    if getattr(original, "_coach_login_try", False):
        return

    @functools.wraps(original)
    def _di_token_post(self: Any, *args: Any, **kwargs: Any) -> Any:
        found = getattr(_TRY, "refresh", None)
        if found is None:  # no login try in this thread
            return original(self, *args, **kwargs)
        if "again" in found:
            return found["again"]()
        try:
            answer = original(self, *args, **kwargs)
        except Exception as exc:
            error = exc

            def fail() -> Any:
                raise error

            found.update(kind=UNREACHABLE, again=fail)
            raise
        if not answer.ok:
            found.update(kind=_status_kind(answer.status_code), again=lambda: answer)
        return answer

    _di_token_post._coach_login_try = True  # type: ignore[attr-defined]
    Client._di_token_post = _di_token_post


# --- the hooks on upstream --------------------------------------------------------------------------------------


def install(guard: Callable[[], Optional[garmin_guard.GarminGuard]]) -> None:
    """Full mode, before upstream's main(): a login that got no answer is tried again. `guard` gives the call guard,
    which exists by then. Idempotent."""
    import garmin_mcp
    from garmin_mcp import token_utils

    describe = getattr(token_utils.describe_token_failure, "__wrapped__", token_utils.describe_token_failure)
    login = getattr(garmin_mcp.init_api, "__wrapped__", garmin_mcp.init_api)

    @functools.wraps(describe)
    def describe_token_failure(token_path: str, error: BaseException) -> Any:
        found = getattr(_TRY, "refresh", None)
        if found is not None:
            kind = kind_of(error, found.get("kind"))
            if kind != REFUSED:
                raise NotReached(kind)
        return describe(token_path, error)

    @functools.wraps(login)
    def init_api(email: Optional[str] = None, password: Optional[str] = None) -> Any:
        def once(email: Optional[str] = None, password: Optional[str] = None) -> Any:
            _TRY.refresh = {}
            try:
                return login(email, password)
            finally:
                _TRY.refresh = None

        try:
            return once(email, password)
        except NotReached as exc:
            _start(once, exc.kind, guard())
            raise NotReached(exc.kind) from None  # the pending client keeps it; its traceback holds no frame of ours

    token_utils.describe_token_failure = describe_token_failure
    garmin_mcp.init_api = init_api
    _install_refresh_watch()


def check() -> None:
    """Raise RuntimeError unless upstream and garminconnect still have what this module reads and wraps (the
    Dockerfile's patch() fails the build when a bump moves it)."""
    import inspect

    import garmin_mcp
    from garmin_mcp import token_utils
    from garminconnect.client import Client

    pending = getattr(garmin_mcp, "_PendingGarminClient", None)
    if not callable(getattr(pending, "login_state", None)):
        raise RuntimeError(
            "launch: upstream's _PendingGarminClient.login_state() is gone; the setup page's "
            "Garmin status needs a new source"
        )
    login = inspect.unwrap(garmin_mcp.init_api)
    explained = True
    if login.__module__ == "garmin_mcp":  # not key mode's, from an earlier main() of this process (tests)
        source = inspect.getsource(login)
        explains = source.find("token_utils.describe_token_failure(tokenstore, token_error)")
        explained = 0 <= explains < source.find("if not email or not password")
    if (
        "init_api(email, password)" not in inspect.getsource(garmin_mcp.main)
        or not callable(getattr(token_utils, "describe_token_failure", None))
        or not explained
        or not {"_client", "_login_error"} <= set(vars(pending(1)))  # type: ignore[misc]
        or not callable(getattr(Client, "_di_token_post", None))
    ):
        raise RuntimeError("launch: the login at the start changed upstream; login_retry.py needs a look")


# --- the retry ---------------------------------------------------------------------------------------------------


def _pauses(first: str) -> Iterator[float]:
    """The seconds to wait before each try; send() the kind of the failure that came of it."""
    failures: Dict[str, int] = {}
    kind = first
    while True:
        start, longest = PAUSES[kind]
        failures[kind] = failures.get(kind, 0) + 1
        pause = min(longest, start * 2.0 ** min(failures[kind] - 1, 30))
        kind = (yield pause * (1 + random.uniform(0, JITTER))) or kind  # noqa: S311 - not a secret


def _note(guard: Optional[garmin_guard.GarminGuard], group: Optional[str]) -> None:
    if guard is not None:
        guard.after_outcome(garmin_guard.TOOL, group)


def _failed(guard: Optional[garmin_guard.GarminGuard], kind: str, pause: float) -> None:
    _note(guard, tool_errors.RATE_LIMITED if kind == RATE_LIMITED else tool_errors.UNAVAILABLE)
    log.warning(
        "garmin login: %s; the stored login is kept and tried again in %d s",
        "Garmin limits its requests" if kind == RATE_LIMITED else "Garmin did not answer",
        pause,
    )


def _held_for(guard: Optional[garmin_guard.GarminGuard]) -> float:
    """Seconds the call guard still refuses calls (a rate limit), else 0."""
    if guard is None:
        return 0.0
    try:
        guard.before_call(garmin_guard.TOOL)
    except garmin_guard.GuardBlocked as blocked:
        return max(1.0, blocked.until - time.time())
    return 0.0


def _superseded(guard: Optional[garmin_guard.GarminGuard]) -> bool:
    """True once the setup page has written a new login (under the refresh lock, so never half-way)."""
    if guard is None:
        return False
    with guard.refresh_lock:
        return garmin_guard._DUMP_OWNER["client"] is not None


def _start(once: Callable[[], Any], kind: str, guard: Optional[garmin_guard.GarminGuard]) -> None:
    pauses = _pauses(kind)
    pause = next(pauses)
    _failed(guard, kind, pause)
    thread = threading.Thread(target=_run, args=(once, pauses, pause, guard), name="garmin-login-retry", daemon=True)
    with _LOCK:
        _STATE["thread"] = thread
    tool_errors.use_start_text(True)
    thread.start()


def _sleep(seconds: float) -> None:
    threading.Event().wait(seconds)


def _run(once: Callable[[], Any], pauses: Any, pause: float, guard: Optional[garmin_guard.GarminGuard]) -> None:
    client = None
    try:
        while True:
            _sleep(pause)
            if _superseded(guard):
                return
            held = _held_for(guard)
            if held:
                pause = held
                continue
            try:
                client = once()
            except NotReached as exc:
                pause = pauses.send(exc.kind)
                _failed(guard, exc.kind, pause)
                continue
            if _superseded(guard):
                client = None
            return
    except Exception as exc:  # noqa: BLE001 - as upstream's own login thread: the tools say the login failed
        log.error("garmin login: a try failed (%s)", type(exc).__name__)
    finally:
        _finish(client, guard)


def _finish(client: Any, guard: Optional[garmin_guard.GarminGuard]) -> None:
    """Hand the outcome to upstream's pending client, which every tool reads."""
    from garmin_mcp import courses

    pending = courses.garmin_client._client
    if client is None:
        pending._login_error = Refused()
        log.warning("garmin login: not tried again; the owner signs in again (docs/garmin-login.md)")
    else:
        pending._client = client  # before the error goes: a tool reads the error first
        pending._login_error = None
        _note(guard, None)
        log.info("garmin login: Garmin answered; the tools work now")
    with _LOCK:
        _STATE["thread"] = None
    tool_errors.use_start_text(False)


def retrying() -> bool:
    """True while a login that got no answer waits for its next try."""
    with _LOCK:
        return _STATE["thread"] is not None


def login_state() -> str:
    """Upstream's /readyz state ("pending", "ready" or "failed"), or RETRYING, read in this process for the setup
    page's dashboard; "unknown" when upstream's pending client is not there (checked at build time: check())."""
    try:
        from garmin_mcp import courses

        state = str(courses.garmin_client._client.login_state())
    except Exception:  # noqa: BLE001 - a status line, never a failure
        return "unknown"
    return RETRYING if state == "failed" and retrying() else state
