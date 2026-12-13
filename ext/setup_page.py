"""The browser setup page: /setup.

After a deploy the owner opens https://<host>/setup, types the owner secret,
logs in to Garmin (password, then the MFA code) or enters a Personal API key,
and copies the connector URL into Claude. No terminal. The page exists only
with the built-in sign-in (a network transport) and SETUP_PAGE not off;
launch.py registers the routes beside /consent.

    GET  /setup              without a session: the owner-secret form;
                             with one: the dashboard
    POST /setup/signin       the owner secret; a new session, 303 to /setup
    POST /setup/signout      ends this session
    POST /setup/signout-all  ends every setup session
    POST /setup/garmin       full mode: Garmin email and password
    POST /setup/mfa          full mode: the MFA code
    POST /setup/cancel       drops this session's half-finished Garmin login
    POST /setup/key          key mode: the Personal API key and its lifetime
    GET  /setup/done         "Garmin connected", then back to the dashboard
    GET  /setup/connector    the connector URL and how to add it in Claude

The rules, in the order every POST checks them:

1. The session: a random 256-bit id in the cookie __Host-coach_setup (Secure,
   HttpOnly, SameSite=Strict, Path=/, 30 minutes, never extended). Only its
   SHA-256 hash is stored (auth_store.setup_sessions). At most 3 live
   sessions; a changed OWNER_SECRET ends them all. On a loopback http
   PUBLIC_URL (a local run) the cookie is coach_setup without Secure: a
   browser may refuse a Secure cookie over plain http. A cookie value this
   server did not issue is ignored, never adopted. No other route reads it.
2. Fetch Metadata: Sec-Fetch-Site must be same-origin; without that header the
   Origin header must equal PUBLIC_URL's origin. "none", same-site, cross-site,
   "Origin: null" and neither header are refused.
3. The form: form-encoded only, at most 8 KB and 10 fields.
4. CSRF: a hidden token on every form but the sign-in (which has no session
   yet): HMAC-SHA256 of the session id's hash under a server key
   (setup_keys), compared in constant time.
5. Step-up: replacing a working Garmin login or a stored key needs the owner
   secret typed again. A session alone can view the status, start a first
   login and sign out.

Nothing is built from the request's Host or X-Forwarded-* headers: the host
shown and the connector URL come from PUBLIC_URL. The page never shows a
secret back: no Garmin password, email, MFA code, key, owner secret, token or
session id. No setup value travels in a URL. Every answer carries the page
headers (secure_form), a CSP with form-action 'self', COOP and CORP
same-origin, and HSTS when PUBLIC_URL is https. Only the connector page has a
script: one fixed inline block for the Copy button, allowed by its hash.

Log lines name events and addresses, never a value: "setup: signed in",
"setup: wrong owner secret", "setup: step-up refused", and setup_garmin's
lines for the Garmin login.
"""

from __future__ import annotations

import base64
import contextlib
import datetime
import hashlib
import hmac
import html
import logging
import os
import re
import secrets
import signal
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, ContextManager, Deque, Dict, List, Mapping, Optional, Tuple, Union
from urllib.parse import quote

import anyio
import anyio.to_thread
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

import auth_config
import auth_http
import garmin_notices
import secure_form
import setup_garmin
import setup_keys
import tool_errors
import version
from auth_config import AuthConfig
from auth_store import SETUP_MAX_SESSIONS, SETUP_SESSION_TTL, AuthStore, hash_secret

log = logging.getLogger("garmin_ext.setup")

COOKIE_HOST = "__Host-coach_setup"  # https: pinned to this exact host, Secure, no Domain
COOKIE_LOCAL = "coach_setup"  # a loopback http PUBLIC_URL only
MAX_BODY = 8192
MAX_FIELDS = 10
STEP_TIMEOUT = 120.0  # seconds a request waits for one Garmin step
RESTART_DELAY = 1.5  # seconds between the answer and the server's own SIGTERM
DONE_REFRESH = 8  # seconds the "connected" page waits before the dashboard
DONE_REFRESH_WATCHER = 20  # ... when entrypoint.sh's watcher restarts the server (it polls every 5 s,
# then gives the token write 10 s; the new process takes a few more)
RESTARTING_REFRESH = 5  # seconds between reloads while the old process still answers
KEY_BANNER_DAYS = 14
KEY_LOG_DAYS = 7
WRONG_WINDOW = 3600.0
WRONG_LOG_MAX = 20  # "wrong owner secret" lines per hour; past that only the summary
_ID_RE = re.compile(r"[A-Za-z0-9_-]{32,128}")

FULL, KEY = "full", "key"
RESTART_SELF, RESTART_WATCHER, RESTART_MANUAL = "self", "watcher", "manual"

EXTRA_HEADERS = {"Cross-Origin-Opener-Policy": "same-origin", "Cross-Origin-Resource-Policy": "same-origin"}
STYLE = (
    "h2{font-size:1.1rem;margin:1.8rem 0 .4rem;border-top:1px solid #ccc;padding-top:1rem}"
    ".host{font-size:1.5rem;font-weight:700;overflow-wrap:anywhere}"
    ".ok{background:#e4f5e1;border:1px solid #7fb777;padding:.6rem .8rem;border-radius:.4rem}"
    "select{width:100%;box-sizing:border-box;padding:.55rem;font-size:1rem}"
    "form.inline{display:inline}ul{padding-left:1.2rem}"
    "@media (prefers-color-scheme:dark){.ok{background:#17351a;border-color:#3c7a3f}h2{border-color:#444}}"
)
# The connector page's only script: the Copy button. Fixed text, allowed by its SHA-256 in that page's CSP;
# it reads nothing but the URL field. Without JavaScript the field is still selectable.
COPY_SCRIPT = (
    "document.getElementById('copy').addEventListener('click',function(){"
    "var f=document.getElementById('url');f.select();"
    "navigator.clipboard.writeText(f.value).then(function(){"
    "document.getElementById('copied').textContent='Copied.';});});"
)
COPY_SCRIPT_HASH = base64.b64encode(hashlib.sha256(COPY_SCRIPT.encode("utf-8")).digest()).decode("ascii")
CONNECTOR_CSP = secure_form.SETUP_CSP + f"; script-src 'sha256-{COPY_SCRIPT_HASH}'"
PRODUCT_NAME = "Coach MCP for Garmin"
# The name the Add custom connector dialog is filled in with (1.2.4; "Garmin" before, which looked like an official
# Garmin connector). scripts/setup.sh prints the same link; test_setup_script keeps the two equal.
CONNECTOR_NAME = PRODUCT_NAME
CLAUDE_ADD_URL = (
    "https://claude.ai/customize/connectors?modal=add-custom-connector"
    f"&connectorName={quote(CONNECTOR_NAME, safe='')}&connectorUrl="
)

TEXT_WRONG_SECRET = "Wrong secret."
TEXT_SESSION_ENDED = "Your setup session ended. Sign in again."
TEXT_REFUSED = "A setup form posted from another site, or from an old copy of this page, is refused."
TEXT_STEP_UP = "Wrong owner secret. Replacing a working Garmin login or key needs the owner secret again."
TEXT_WRONG_MODE_FULL = "This server uses a Personal API key (GARMIN_AUTH=key): there is no Garmin login here."
TEXT_WRONG_MODE_KEY = "This server logs in to Garmin with a password (GARMIN_AUTH=full): it uses no key."
TEXT_KEY_FROM_ENV = (
    "The key comes from the server's variables (GARMIN_PERSONAL_API_KEY). Change it there, or "
    "delete the variable to manage the key here."
)
TEXT_KEY_SHAPE = "This is not a whole Personal API key: copy the key again from Garmin Connect. Nothing was sent."
TEXT_KEY_REFUSED = "Garmin refused this key. Make a new key in Garmin Connect and paste it here. Nothing was stored."
TEXT_KEY_NO_ANSWER = "Garmin did not answer, so the key could not be checked. It was not stored. Try again later."
TEXT_KEY_BUSY = "A key check is already running. Reload this page in a minute."
TEXT_KEY_CAPPED = "Too many key checks from this page. The next one is possible at {when}."
TEXT_KEY_NOT_SAVED = "Garmin accepted the key, but the server could not store it (ref {ref})."
TEXT_FAILED = "The setup page could not finish this request. Nothing was changed."


def supervised(environ: Mapping[str, str] = os.environ) -> bool:
    """True when entrypoint.sh's loop started this process (its pid file names this pid): only then does a
    server that stops itself come back by itself."""
    path = os.path.join(environ.get("TMPDIR") or "/tmp", "garmin-mcp.pid")
    try:
        with open(path, encoding="ascii") as handle:
            return handle.read(32).strip() == str(os.getpid())
    except (OSError, ValueError):
        return False


def _terminate_soon() -> None:
    """SIGTERM to this process after RESTART_DELAY, so the answer leaves first. uvicorn exits 0 or 143, which
    entrypoint.sh counts as a requested restart (1 s, no backoff)."""
    timer = threading.Timer(RESTART_DELAY, os.kill, (os.getpid(), signal.SIGTERM))
    timer.daemon = True
    timer.start()


class Restarter:
    """What happens after new Garmin credentials were stored. Only a successful login or key change calls
    it, so a session cannot restart the server in a loop.

    `how` is RESTART_SELF (this process stops itself and the supervisor starts it again), RESTART_WATCHER
    (full mode's first login: entrypoint.sh's watcher sees the new token file and restarts the server, so
    the page does nothing and there is exactly one restart) or RESTART_MANUAL (no supervisor: the owner
    restarts the server)."""

    def __init__(
        self, *, supervised: bool, tokens_at_start: bool, terminate: Callable[[], None] = _terminate_soon
    ) -> None:
        self._supervised = supervised
        self._tokens_at_start = tokens_at_start
        self._terminate = terminate
        self.how = RESTART_MANUAL

    @property
    def pending(self) -> bool:
        """True once this process asked for a restart that a supervisor carries out: from then on it is the
        old process, and what it shows of the login is about to change."""
        return self.how in (RESTART_SELF, RESTART_WATCHER)

    def after_login(self) -> None:
        if not self._supervised:
            self.how = RESTART_MANUAL
        elif self._tokens_at_start:
            self.how = RESTART_SELF
            self._terminate()
        else:
            self.how = RESTART_WATCHER

    def after_key(self) -> None:
        if not self._supervised:
            self.how = RESTART_MANUAL
            return
        self.how = RESTART_SELF
        log.info("setup: key stored; restarting")
        self._terminate()


class WrongSecrets:
    """Wrong owner secrets typed on the setup page in the last hour (memory only). There is no lockout a
    stranger could trip; the per-address rate limit is auth_http's. One WARNING line per wrong secret up to
    WRONG_LOG_MAX an hour, and one summary line an hour while there were any."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._hits: Deque[Tuple[float, str]] = deque(maxlen=10000)
        self._summary_at = clock()

    def _prune(self, now: float) -> None:
        while self._hits and self._hits[0][0] <= now - WRONG_WINDOW:
            self._hits.popleft()

    def add(self, ip: str, what: str) -> None:
        with self._lock:
            now = self._clock()
            self._prune(now)
            self._hits.append((now, ip))
            quiet = len(self._hits) > WRONG_LOG_MAX
        if not quiet:
            log.warning("setup: %s from %s", what, ip)

    def counts(self) -> Tuple[int, int]:
        """(wrong secrets in the last hour, addresses they came from)."""
        with self._lock:
            self._prune(self._clock())
            return len(self._hits), len({ip for _, ip in self._hits})

    def summarize(self) -> None:
        """Log the hourly summary when one is due (called on every setup request)."""
        with self._lock:
            now = self._clock()
            if now - self._summary_at < WRONG_WINDOW:
                return
            self._summary_at = now
            self._prune(now)
            total, addresses = len(self._hits), len({ip for _, ip in self._hits})
        if total:
            log.warning("setup: %d wrong owner secrets in the last hour from %d addresses", total, addresses)


@dataclass
class SetupPage:
    """Everything the routes need. launch.py builds it once, after the sign-in (build())."""

    config: AuthConfig
    store: AuthStore
    keys: setup_keys.SetupKeys
    mode: str  # FULL or KEY (GARMIN_AUTH; the page never changes it)
    restarter: Restarter
    login: Optional[setup_garmin.GarminLogin] = None  # full mode
    key_folder: str = ""  # key mode: where the sealed key lives
    key_from_env: bool = False  # key mode: GARMIN_PERSONAL_API_KEY is set
    probe_key: Optional[Callable[[str], None]] = None  # key mode: one token request (key_mode.probe_key)
    key_ok: Callable[[str], bool] = lambda key: False  # key mode: the key's shape (key_mode.key_ok)
    key_cache: Optional[str] = None  # key mode: the token cache file of the key in use
    login_state: Callable[[], str] = lambda: "unknown"  # upstream's /readyz state, read server-side
    # How the last Garmin calls ended (the call guard's record, garmin_notices): times and fixed groups only.
    outcomes: Callable[[], garmin_notices.Outcomes] = garmin_notices.Outcomes
    # Around a Garmin step's thread (tests). Not upstream's per-thread stderr silence: the step's WARNING
    # lines (a failed login, Garmin's rate limit) are written from that thread and must reach the log.
    thread_context: Callable[[], ContextManager[Any]] = contextlib.nullcontext
    clock: Callable[[], float] = time.time
    step_timeout: float = STEP_TIMEOUT
    wrong: WrongSecrets = field(default_factory=WrongSecrets)
    key_lock: threading.Lock = field(default_factory=threading.Lock)
    key_last: Optional[Tuple[float, setup_garmin.Outcome]] = None  # how the last key check ended, and when
    on_rate_limit: Optional[Callable[[], None]] = None  # key mode: after Garmin's rate limit (the call guard's)
    _limiter: Optional[anyio.CapacityLimiter] = None

    @property
    def https(self) -> bool:
        return self.config.public_url.startswith("https://")

    @property
    def cookie_name(self) -> str:
        return COOKIE_HOST if self.https else COOKIE_LOCAL

    def limiter(self) -> anyio.CapacityLimiter:
        # Two threads: one Garmin step, and one more that finds the step lock taken and answers "busy".
        if self._limiter is None:
            self._limiter = anyio.CapacityLimiter(2)
        return self._limiter


# --- answers -----------------------------------------------------------------------------------------------


def _page(title: str, body: str, status: int = 200, *, csp: str = secure_form.SETUP_CSP, head: str = "") -> Response:
    # Every page ends with the server's version (ext/version.py, as in serverInfo), for bug reports.
    footer = f'<p class="small">{html.escape(PRODUCT_NAME)} {html.escape(version.VERSION)}</p>'
    return secure_form.page(title, body + footer, status, STYLE, csp=csp, extra_headers=EXTRA_HEADERS, head=head)


def _redirect(path: str) -> Response:
    # 303 after a POST; always a path on this server, never a URL from the request.
    return RedirectResponse(
        path,
        status_code=303,
        headers={"Cache-Control": "no-store", "Pragma": "no-cache", "Referrer-Policy": "no-referrer"},
    )


def _message(status: int, title: str, text: str, back: bool = True) -> Response:
    link = f'<p><a href="{auth_config.SETUP_PATH}">Back to the setup page</a></p>' if back else ""
    return _page(title, f'<p class="error" role="alert">{html.escape(text)}</p>{link}', status)


def _cookie(page: SetupPage, value: str, max_age: int) -> str:
    secure = "; Secure" if page.https else ""
    return f"{page.cookie_name}={value}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Strict{secure}"


def _ip(request: Request) -> str:
    return auth_http.bucket_key(auth_http.client_ip(dict(request.scope)))


def _same_secret(given: str, expected: str) -> bool:
    """Constant-time compare, on digests (owner_auth._same_secret's rule: a form value may hold any text)."""
    return hmac.compare_digest(
        hashlib.sha256(given.encode("utf-8", "surrogateescape")).digest(),
        hashlib.sha256(expected.encode("utf-8")).digest(),
    )


def _clock_text(epoch: float) -> str:
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%H:%M UTC")


def _day_text(day: datetime.date) -> str:
    return f"{day.day} {day.strftime('%B %Y')}"


# --- sessions and the POST checks -----------------------------------------------------------------------------


def _session(page: SetupPage, request: Request) -> Optional[Dict[str, Any]]:
    """The live session of this request's cookie (with its id hash under "id_hash"), or None. A value this
    server did not issue finds no row and is ignored."""
    value = request.cookies.get(page.cookie_name) or ""
    if not _ID_RE.fullmatch(value):
        return None
    return page.store.get_setup_session(hash_secret(value))


def _fetch_ok(page: SetupPage, request: Request) -> bool:
    return secure_form.fetch_site_ok(
        request.headers.get("sec-fetch-site"),
        request.headers.get("origin"),
        page.config.public_url,
        allow_none=False,
        origin_fallback=True,
    )


async def _fields(request: Request) -> Union[Dict[str, List[str]], Response]:
    try:
        body = await secure_form.read_body(request, MAX_BODY)
        if not secure_form.form_media_ok(request):
            raise secure_form.FormError(secure_form.NOT_A_FORM)
        return secure_form.parse_fields(body, MAX_FIELDS)
    except secure_form.FormError as exc:
        if exc.kind == secure_form.TOO_LARGE:
            return _message(413, "Request too large", "The form was too large.")
        return _message(400, "Bad request", "Send the form from the setup page.")


Checked = Tuple[Dict[str, Any], Dict[str, List[str]]]


async def _checked(page: SetupPage, request: Request) -> Union[Checked, Response]:
    """Checks 1 to 4 of the module text for a POST that needs a session: (session row, fields) or the
    refusal."""
    session = _session(page, request)
    if session is None:
        return _message(403, "Signed out", TEXT_SESSION_ENDED)
    if not _fetch_ok(page, request):
        return _message(403, "Refused", TEXT_REFUSED)
    fields = await _fields(request)
    if isinstance(fields, Response):
        return fields
    if not page.keys.csrf_ok(session["id_hash"], secure_form.first(fields, "csrf")):
        return _message(403, "Refused", TEXT_REFUSED)
    return session, fields


def _step_up_ok(page: SetupPage, request: Request, fields: Mapping[str, List[str]]) -> bool:
    """Check 5: the owner secret typed again. A wrong one counts like a wrong sign-in; the session stays."""
    if _same_secret(secure_form.first(fields, "owner_secret") or "", page.config.owner_secret):
        return True
    page.wrong.add(_ip(request), "step-up refused")
    return False


async def _in_thread(page: SetupPage, fn: Callable[..., Any], *args: Any) -> Any:
    """Run a blocking Garmin step in a worker thread and wait up to step_timeout for it; None when the wait
    ended first. The thread is never cancelled: it ends by itself, and the step's own lock is held until
    then, so no second Garmin step starts meanwhile."""

    def run() -> Any:
        with page.thread_context():
            return fn(*args)

    result: Any = None
    with anyio.move_on_after(page.step_timeout):
        result = await anyio.to_thread.run_sync(run, abandon_on_cancel=True, limiter=page.limiter())
    # Logged here, on the server's own thread: upstream's stdout filter drops what other threads write, so
    # the worker's INFO lines do not reach the log of a served process (its WARNING lines, on stderr, do).
    kind = getattr(result, "kind", None)
    log.info("setup: Garmin step ended (%s)", kind if isinstance(kind, str) else "still running")
    return result


# --- the pages -------------------------------------------------------------------------------------------------


def _host_line(page: SetupPage) -> str:
    return (
        f'<p>You are setting up</p><p class="host">{html.escape(page.config.host)}</p>'
        '<p class="small">Check that your browser\'s address bar shows this name before you type a secret.</p>'
    )


def _signin_page(page: SetupPage, error: Optional[str] = None, status: int = 200) -> Response:
    alert = f'<p class="error" role="alert">{html.escape(error)}</p>' if error else ""
    body = (
        f"{_host_line(page)}{alert}"
        '<form method="post" action="/setup/signin">'
        '<label for="username">Username</label>'
        f'<input id="username" name="username" value="{setup_garmin.OWNER_NAME}" autocomplete="username" readonly>'
        '<label for="secret">Owner secret</label>'
        '<input id="secret" type="password" name="secret" autocomplete="current-password" required autofocus>'
        '<button type="submit">Sign in</button>'
        "</form>"
        '<p class="small">The owner secret is set on the server as OWNER_SECRET (your deploy made it: look in '
        "the service's variables).</p>"
    )
    return _page(f"Set up {PRODUCT_NAME}", body, status)


def _csrf(page: SetupPage, session: Mapping[str, Any]) -> str:
    return f'<input type="hidden" name="csrf" value="{page.keys.csrf_token(session["id_hash"])}">'


def _step_up_field(what: str) -> str:
    return (
        f'<label for="owner_secret">Owner secret (needed to replace {what})</label>'
        '<input id="owner_secret" type="password" name="owner_secret" autocomplete="current-password" required>'
    )


def _calls_section(page: SetupPage) -> str:
    """The last Garmin success and failure (garmin_notices.lines), so the owner sees a failing login before a
    tool breaks in a chat. A warning when the last outcome is a failure that still calls for action."""
    try:
        outcomes, now = page.outcomes(), page.clock()
        text = garmin_notices.lines(outcomes, now)
        failing = outcomes.failing_now(now)
    except Exception:  # noqa: BLE001 - a status block, never a failure of the page
        return ""
    # When it fails, the last line says so and what to do: shown as a warning.
    last = len(text) - 1 if failing else -1
    items = "".join(
        f'<p class="{"warn" if i == last else "small"}">{html.escape(line)}</p>' for i, line in enumerate(text)
    )
    return f"<h2>Garmin calls</h2>{items}"


def _garmin_section(page: SetupPage, session: Mapping[str, Any]) -> str:
    login = page.login
    if login is None:
        return ""
    csrf = _csrf(page, session)
    present = setup_garmin.tokens_present(login.token_path)
    state = page.login_state()
    if present and state == "ready":
        status = '<p class="ok">Garmin is connected.</p>'
    elif present:
        status = (
            '<p class="warn">Garmin tokens are stored, but the server has not loaded a working login'
            + (" yet (it is still starting)." if state == "pending" else ". Log in again below.")
            + "</p>"
        )
    else:
        status = '<p class="warn">Garmin is not connected yet. Log in below.</p>'
    written = setup_garmin.token_time(login.token_path)
    if written is not None:
        day = datetime.datetime.fromtimestamp(written, datetime.timezone.utc).date()
        status += (
            f'<p class="small">The stored login was last renewed on {html.escape(_day_text(day))}. A Garmin '
            "login lasts about six months; when tools start to answer that the login expired, log in "
            "again here.</p>"
        )
    closed = login.closed_until()
    if closed is not None:
        status += (
            '<p class="warn">'
            + html.escape(setup_garmin.TEXT_CLOSED.format(when=setup_garmin.when_text(closed)))
            + "</p>"
        )
    left = login.codes_left(session["id_hash"])
    if left is not None:
        form = (
            "<p>Garmin asked for a code. Type the code from your Garmin email or authenticator app.</p>"
            '<form method="post" action="/setup/mfa" autocomplete="off">'
            f"{csrf}"
            '<label for="mfa_code">Garmin code</label>'
            '<input id="mfa_code" name="mfa_code" autocomplete="one-time-code" inputmode="numeric" '
            'pattern="[0-9 ]*" maxlength="12" required autofocus>'
            '<button type="submit">Send code</button>'
            "</form>"
            f'<form method="post" action="/setup/cancel">{csrf}'
            '<button type="submit">Cancel this login</button></form>'
            f'<p class="small">Tries left: {left}. The code step ends ten minutes after the password.</p>'
        )
    elif login.running():
        form = f"<p>{html.escape(setup_garmin.TEXT_BUSY)}</p>"
    else:
        form = (
            '<form method="post" action="/setup/garmin" autocomplete="off">'
            f"{csrf}"
            '<label for="garmin_email">Garmin email</label>'
            '<input id="garmin_email" type="email" name="garmin_email" autocomplete="off" autocapitalize="none" '
            'spellcheck="false" required>'
            '<label for="garmin_password">Garmin password</label>'
            '<input id="garmin_password" type="password" name="garmin_password" autocomplete="off" required>'
            f"{_step_up_field('a working Garmin login') if present else ''}"
            f'<button type="submit">{"Log in again" if present else "Log in to Garmin"}</button>'
            "</form>"
            '<p class="small">Your Garmin email and password are used for one login and are not stored or '
            "logged; the server keeps only the tokens Garmin returns. If your password manager offers the owner "
            "secret in the Garmin password field, do not use it: the page refuses it.</p>"
        )
    other = (
        "<h2>Use a Personal API key instead</h2>"
        '<p class="small">Garmin\'s official Personal API key needs no password here, but serves fewer tools and '
        "expires after 30 to 365 days. To switch, set GARMIN_AUTH=key in the server's variables (Railway: the "
        "service's Variables tab; Render: Environment; Docker: .env), redeploy, then come back to this page. "
        "This page cannot change the mode.</p>"
    )
    return f"<h2>Garmin login</h2>{status}{form}{other}"


def _key_section(page: SetupPage, session: Mapping[str, Any]) -> str:
    stored = setup_keys.has_stored_key(page.key_folder)
    state = page.login_state()
    if page.key_from_env:
        status = '<p class="ok">' + html.escape(TEXT_KEY_FROM_ENV) + "</p>"
        form = ""
    else:
        if stored and state == "ready":
            status = '<p class="ok">A Personal API key is stored and Garmin accepts it.</p>'
        elif stored:
            status = '<p class="warn">A Personal API key is stored. Replace it below when Garmin refuses it.</p>'
        else:
            status = '<p class="warn">No Personal API key yet. Paste one below.</p>'
        expires = setup_keys.key_expires_on(page.key_folder) if stored else None
        if expires is not None:
            today = datetime.datetime.fromtimestamp(page.clock(), datetime.timezone.utc).date()
            css = "warn" if (expires - today).days <= KEY_BANNER_DAYS else "small"
            status += (
                f'<p class="{css}">You said this key expires on {html.escape(_day_text(expires))}. Make a new '
                "key in Garmin Connect before then and paste it here.</p>"
            )
        options = "".join(
            f'<option value="{days}"{" selected" if days == 365 else ""}>{days} days</option>'
            for days in setup_keys.LIFETIMES
        )
        form = (
            '<form method="post" action="/setup/key" autocomplete="off">'
            f"{_csrf(page, session)}"
            '<label for="garmin_key">Garmin Personal API key</label>'
            '<input id="garmin_key" type="password" name="garmin_key" autocomplete="off" required>'
            '<label for="lifetime">The lifetime you chose for it in Garmin Connect</label>'
            f'<select id="lifetime" name="lifetime">{options}<option value="0">I do not know</option></select>'
            f"{_step_up_field('the stored key') if stored else ''}"
            f'<button type="submit">{"Replace the key" if stored else "Store the key"}</button>'
            "</form>"
            '<p class="small">The server checks the key with Garmin once, then stores it encrypted on its volume. '
            "The page never shows it again.</p>"
        )
        if page.key_lock.locked():
            form = f"<p>{html.escape(TEXT_KEY_BUSY)}</p>"
    other = (
        "<h2>Log in with your Garmin password instead</h2>"
        '<p class="small">A full Garmin login serves every tool. To switch, set GARMIN_AUTH=full in the server\'s '
        "variables (Railway: the service's Variables tab; Render: Environment; Docker: .env), redeploy, then "
        "come back to this page. This page cannot change the mode.</p>"
    )
    return f"<h2>Garmin Personal API key</h2>{status}{form}{other}"


def _sessions_section(page: SetupPage, session: Mapping[str, Any]) -> str:
    csrf = _csrf(page, session)
    rows = "".join(
        f"<li>since {html.escape(_clock_text(row['created_at']))} from {html.escape(str(row['ip']))}"
        f"{' (this one)' if row['id_hash'] == session['id_hash'] else ''}</li>"
        for row in page.store.list_setup_sessions()
    )
    wrong, addresses = page.wrong.counts()
    noun = "address" if addresses == 1 else "addresses"
    guesses = (
        f'<p class="warn">Wrong owner secrets typed on this page in the last hour: {wrong}, from {addresses} '
        f"{noun}.</p>"
        if wrong
        else ""
    )
    return (
        "<h2>This setup session</h2>"
        f"{guesses}<p>Signed-in setup sessions (each ends 30 minutes after its sign-in):</p><ul>{rows}</ul>"
        f'<form class="inline" method="post" action="/setup/signout">{csrf}<button type="submit">Sign out</button>'
        f'</form><form class="inline" method="post" action="/setup/signout-all">{csrf}'
        '<button type="submit">Sign out everywhere</button></form>'
        '<p class="small">Once Garmin works you can turn this page off: set SETUP_PAGE=off in the server\'s '
        "variables. The server keeps the Garmin login or key it has; turn the page on again to change it.</p>"
    )


def _dashboard(
    page: SetupPage, session: Mapping[str, Any], *, alert: Optional[str] = None, status: int = 200
) -> Response:
    note = f'<p class="error" role="alert">{html.escape(alert)}</p>' if alert else ""
    garmin = _garmin_section(page, session) if page.mode == FULL else _key_section(page, session)
    garmin += _calls_section(page)
    connect = (
        "<h2>Connect Claude</h2><p>When Garmin is connected, add this server to Claude: "
        '<a href="/setup/connector">the connector URL and the steps</a>.</p>'
    )
    return _page(
        f"Set up {PRODUCT_NAME}", f"{_host_line(page)}{note}{garmin}{connect}{_sessions_section(page, session)}", status
    )


def _restart_wait(how: str) -> str:
    return "a few seconds" if how == RESTART_SELF else "about 30 seconds"


def _refresh(seconds: int) -> str:
    return f'<meta http-equiv="refresh" content="{seconds};url={auth_config.SETUP_PATH}">'


def _done_page(page: SetupPage) -> Response:
    how = page.restarter.how
    if how == RESTART_MANUAL:
        text = (
            "The new Garmin credentials are stored. Restart the server now so it loads them (nothing "
            "restarts it by itself here)."
        )
        head = ""
    else:
        text = (
            f"The server restarts now to load the new credentials; that takes {_restart_wait(how)}. This page "
            "goes back to the dashboard by itself."
        )
        head = _refresh(DONE_REFRESH if how == RESTART_SELF else DONE_REFRESH_WATCHER)
    body = (
        f'<p class="ok">{html.escape(text)}</p>'
        '<p>Next: <a href="/setup/connector">connect Claude</a>.</p>'
        f'<p><a href="{auth_config.SETUP_PATH}">Back to the setup page</a></p>'
    )
    return _page("Garmin connected", body, head=head)


def _restarting_page(page: SetupPage) -> Response:
    """The dashboard of the old process while its restart is pending: it has not loaded the new credentials
    and never will, so its login status ("log in again") would be wrong. It reloads until the new process
    answers (Caddy's own "restarting" page covers the moment between the two)."""
    text = (
        f"The server is restarting to load the new Garmin credentials; that takes "
        f"{_restart_wait(page.restarter.how)}. This page reloads by itself."
    )
    body = (
        f'<p class="ok" role="status">{html.escape(text)}</p>'
        '<p>Meanwhile: <a href="/setup/connector">connect Claude</a>.</p>'
    )
    return _page("Restarting", body, head=_refresh(RESTARTING_REFRESH))


def connector_link(resource_url: str) -> str:
    """claude.ai's "add custom connector" dialog, filled in with this server's URL."""
    return CLAUDE_ADD_URL + quote(resource_url, safe="")


def _connector_page(page: SetupPage) -> Response:
    url = page.config.resource_url  # PUBLIC_URL + /mcp: never from Host or X-Forwarded-*
    host = html.escape(page.config.host)
    body = (
        "<p>Add this server to Claude as a custom connector. Its URL:</p>"
        f'<input id="url" value="{html.escape(url)}" readonly aria-label="Connector URL">'
        '<button id="copy" type="button">Copy</button> <span id="copied" class="small" role="status"></span>'
        "<h2>In Claude</h2>"
        f'<p><a href="{html.escape(connector_link(url))}" target="_blank" rel="noopener noreferrer">'
        "Open Claude's Add custom connector dialog with this URL filled in</a>, or do it by hand:</p>"
        "<ol><li>In Claude, open Settings, then Connectors, and choose Add custom connector.</li>"
        "<li>Name it Garmin and paste the URL above. Leave the advanced settings empty.</li>"
        "<li>Press Connect. Claude opens this server's sign-in page.</li>"
        f"<li>On that page, check that the address bar shows <b>{host}</b>, then type the owner secret and "
        "press Approve.</li></ol>"
        f'<p><a href="{auth_config.SETUP_PATH}">Back to the setup page</a></p>'
        f"<script>{COPY_SCRIPT}</script>"
    )
    return _page("Connect Claude", body, csp=CONNECTOR_CSP)


# --- the handlers ---------------------------------------------------------------------------------------------


async def _get_setup(page: SetupPage, request: Request) -> Response:
    session = _session(page, request)
    if session is None:
        return _signin_page(page)
    if page.restarter.pending and page.login_state() != "ready":
        return _restarting_page(page)
    alert = None
    if page.login is not None:
        last = page.login.last_outcome()
        if last is not None and last.kind in (setup_garmin.FAILED, setup_garmin.CLOSED):
            alert = "The last Garmin login from this page: " + last.text
    elif page.key_last is not None and page.clock() - page.key_last[0] < setup_garmin.MFA_TTL:
        if page.key_last[1].kind in (setup_garmin.FAILED, setup_garmin.CLOSED):
            alert = "The last key check from this page: " + page.key_last[1].text
    return _dashboard(page, session, alert=alert)


async def _post_signin(page: SetupPage, request: Request) -> Response:
    if not _fetch_ok(page, request):
        return _message(403, "Refused", TEXT_REFUSED)
    fields = await _fields(request)
    if isinstance(fields, Response):
        return fields
    ip = _ip(request)
    if not _same_secret(secure_form.first(fields, "secret") or "", page.config.owner_secret):
        page.wrong.add(ip, "wrong owner secret")
        return _signin_page(page, TEXT_WRONG_SECRET, 403)
    old = _session(page, request)
    if old is not None:
        page.store.delete_setup_session(old["id_hash"])  # a new id on every sign-in
        if page.login is not None:
            page.login.cancel(old["id_hash"])
    session_id = secrets.token_urlsafe(32)
    live, ended = page.store.create_setup_session(hash_secret(session_id), ip=ip)
    if page.login is not None:
        for id_hash in ended:
            page.login.cancel(id_hash)
    log.info("setup: signed in (session %d of %d) from %s", live, SETUP_MAX_SESSIONS, ip)
    response = _redirect(auth_config.SETUP_PATH)
    response.headers.append("Set-Cookie", _cookie(page, session_id, int(SETUP_SESSION_TTL)))
    return response


async def _post_signout(page: SetupPage, request: Request, everywhere: bool = False) -> Response:
    checked = await _checked(page, request)
    if isinstance(checked, Response):
        return checked
    session, _ = checked
    if everywhere:
        page.store.delete_setup_sessions()
        if page.login is not None:
            page.login.cancel()
        log.info("setup: every setup session signed out from %s", _ip(request))
    else:
        page.store.delete_setup_session(session["id_hash"])
        if page.login is not None:
            page.login.cancel(session["id_hash"])
    response = _redirect(auth_config.SETUP_PATH)
    response.headers.append("Set-Cookie", _cookie(page, "", 0))
    return response


_OUTCOME_STATUS = {
    setup_garmin.NEEDS_MFA: 200,
    setup_garmin.REFUSED: 400,
    setup_garmin.BUSY: 409,
    setup_garmin.CLOSED: 429,
    setup_garmin.CAPPED: 429,
    setup_garmin.FAILED: 400,
    setup_garmin.NO_LOGIN: 400,
}


def _login_answer(page: SetupPage, session: Mapping[str, Any], outcome: Optional[setup_garmin.Outcome]) -> Response:
    if outcome is None or (outcome.kind == setup_garmin.BUSY and outcome.text != setup_garmin.TEXT_BUSY_OTHER):
        # The step is still running (this request stopped waiting), or an earlier one is: a 303 to the
        # dashboard, which shows the running step, then the code form or the outcome. An answer to the POST
        # itself would send the form again on a reload.
        return _redirect(auth_config.SETUP_PATH)
    if outcome.kind == setup_garmin.DONE:
        return _redirect("/setup/done")
    waiting = outcome.kind == setup_garmin.NEEDS_MFA and outcome.text == setup_garmin.TEXT_NEEDS_MFA
    return _dashboard(
        page, session, alert=None if waiting else outcome.text, status=_OUTCOME_STATUS.get(outcome.kind, 400)
    )


async def _post_garmin(page: SetupPage, request: Request) -> Response:
    checked = await _checked(page, request)
    if isinstance(checked, Response):
        return checked
    session, fields = checked
    login = page.login
    if login is None:
        return _message(409, "Not in this mode", TEXT_WRONG_MODE_FULL)
    if setup_garmin.tokens_present(login.token_path) and not _step_up_ok(page, request, fields):
        return _dashboard(page, session, alert=TEXT_STEP_UP, status=403)
    email = secure_form.first(fields, "garmin_email") or ""
    password = secure_form.first(fields, "garmin_password") or ""
    refused = login.refusal(email, password)  # before any thread, any count and any Garmin call
    if refused is not None:
        return _login_answer(page, session, refused)
    return _login_answer(
        page, session, await _in_thread(page, login.submit_password, session["id_hash"], email, password)
    )


async def _post_mfa(page: SetupPage, request: Request) -> Response:
    checked = await _checked(page, request)
    if isinstance(checked, Response):
        return checked
    session, fields = checked
    if page.login is None:
        return _message(409, "Not in this mode", TEXT_WRONG_MODE_FULL)
    code = secure_form.first(fields, "mfa_code") or ""
    return _login_answer(page, session, await _in_thread(page, page.login.submit_code, session["id_hash"], code))


async def _post_cancel(page: SetupPage, request: Request) -> Response:
    checked = await _checked(page, request)
    if isinstance(checked, Response):
        return checked
    session, _ = checked
    if page.login is not None:
        page.login.cancel(session["id_hash"])
    return _redirect(auth_config.SETUP_PATH)


def _key_failed(page: SetupPage, exc: BaseException) -> setup_garmin.Outcome:
    """The outcome of a key check that raised. Garmin's rate limit stops the page's Garmin logins and key
    checks as a login's does (setup_garmin.rate_limited); the rest is a fixed line."""
    names = [cls.__name__ for cls in type(exc).__mro__]
    if "KeyModeRateLimited" in names:
        return setup_garmin.rate_limited(
            page.store, page.clock(), page.on_rate_limit, "Garmin rate limit at the key check"
        )
    log.warning("setup: the key check failed (%s)", type(exc).__name__)
    return setup_garmin.Outcome(
        setup_garmin.FAILED, TEXT_KEY_REFUSED if "KeyModeLoginError" in names else TEXT_KEY_NO_ANSWER
    )


def store_key(page: SetupPage, key: str, lifetime: int) -> setup_garmin.Outcome:
    """Check `key` with Garmin once and, when Garmin accepts it, seal it on the volume and restart.
    Blocking: called from a worker thread. One check at a time, under the same per-server caps and Garmin
    rate-limit stop as the login. Never raises; the log gets class names only."""
    if not page.key_lock.acquire(blocking=False):
        return setup_garmin.Outcome(setup_garmin.BUSY, TEXT_KEY_BUSY)
    try:
        outcome = _check_and_store_key(page, key, lifetime)
        page.key_last = (page.clock(), outcome)  # for the dashboard, when the request stopped waiting
        return outcome
    finally:
        page.key_lock.release()


def _check_and_store_key(page: SetupPage, key: str, lifetime: int) -> setup_garmin.Outcome:
    """store_key's work, under its lock."""
    now = page.clock()
    until = setup_garmin.closed_until(page.store, now)
    if until is not None:
        return setup_garmin.Outcome(
            setup_garmin.CLOSED, setup_garmin.TEXT_CLOSED.format(when=setup_garmin.when_text(until)), until=until
        )
    until = setup_garmin.cap_until(page.store, setup_garmin.KIND_KEY, setup_garmin.KEY_CAPS, now)
    if until is not None:
        return setup_garmin.Outcome(
            setup_garmin.CAPPED, TEXT_KEY_CAPPED.format(when=setup_garmin.when_text(until)), until=until
        )
    page.store.add_setup_attempt(setup_garmin.KIND_KEY, setup_garmin.OUT_SUBMIT)
    with tool_errors.secret_scope(key):
        try:
            if page.probe_key is not None:
                page.probe_key(key)
        except Exception as exc:  # noqa: BLE001 - a fixed page line; the class name only in the log
            return _key_failed(page, exc)
        try:
            setup_keys.store_key(
                page.keys,
                page.key_folder,
                key,
                lifetime,
                datetime.datetime.fromtimestamp(now, datetime.timezone.utc).date(),
            )
            if page.key_cache:
                with contextlib.suppress(OSError):
                    os.unlink(page.key_cache)  # the old key's access token
        except Exception as exc:  # noqa: BLE001
            ref = secrets.token_hex(4)
            log.warning("setup: the key was not stored (%s, ref %s)", type(exc).__name__, ref)
            return setup_garmin.Outcome(setup_garmin.FAILED, TEXT_KEY_NOT_SAVED.format(ref=ref))
    page.restarter.after_key()
    return setup_garmin.Outcome(setup_garmin.DONE, setup_garmin.TEXT_DONE)


async def _post_key(page: SetupPage, request: Request) -> Response:
    checked = await _checked(page, request)
    if isinstance(checked, Response):
        return checked
    session, fields = checked
    if page.mode != KEY:
        return _message(409, "Not in this mode", TEXT_WRONG_MODE_KEY)
    if page.key_from_env:
        return _dashboard(page, session, alert=TEXT_KEY_FROM_ENV, status=409)
    if setup_keys.has_stored_key(page.key_folder) and not _step_up_ok(page, request, fields):
        return _dashboard(page, session, alert=TEXT_STEP_UP, status=403)
    key = (secure_form.first(fields, "garmin_key") or "").strip()
    if _same_secret(key, page.config.owner_secret):
        return _dashboard(
            page,
            session,
            alert="This looks like the owner secret, not a Garmin key. Nothing was sent to Garmin.",
            status=400,
        )
    if not page.key_ok(key):
        return _dashboard(page, session, alert=TEXT_KEY_SHAPE, status=400)
    raw = secure_form.first(fields, "lifetime") or "0"
    lifetime = int(raw) if raw in {str(days) for days in setup_keys.LIFETIMES} else 0
    return _login_answer(page, session, await _in_thread(page, store_key, page, key, lifetime))


async def _get_done(page: SetupPage, request: Request) -> Response:
    if _session(page, request) is None:
        return _redirect(auth_config.SETUP_PATH)
    return _done_page(page)


async def _get_connector(page: SetupPage, request: Request) -> Response:
    if _session(page, request) is None:
        return _redirect(auth_config.SETUP_PATH)
    return _connector_page(page)


Handler = Callable[[SetupPage, Request], Awaitable[Response]]


async def _post_signout_all(page: SetupPage, request: Request) -> Response:
    return await _post_signout(page, request, everywhere=True)


ROUTES: Tuple[Tuple[str, str, Handler], ...] = (
    (auth_config.SETUP_PATH, "GET", _get_setup),
    ("/setup/done", "GET", _get_done),
    ("/setup/connector", "GET", _get_connector),
    ("/setup/signin", "POST", _post_signin),
    ("/setup/signout", "POST", _post_signout),
    ("/setup/signout-all", "POST", _post_signout_all),
    ("/setup/garmin", "POST", _post_garmin),
    ("/setup/mfa", "POST", _post_mfa),
    ("/setup/cancel", "POST", _post_cancel),
    ("/setup/key", "POST", _post_key),
)


def _endpoint(page: SetupPage, handler: Handler) -> Callable[[Request], Awaitable[Response]]:
    """One wrapper for every route: the periodic housekeeping, a fixed page instead of a traceback when
    anything fails (uvicorn's error log would print the frames of a login), and the headers every answer
    carries."""

    async def endpoint(request: Request) -> Response:
        try:
            page.wrong.summarize()
            if page.login is not None:
                page.login.purge()
            response = await handler(page, request)
        except Exception as exc:  # noqa: BLE001 - never a traceback with a form's values in its frames
            log.error("setup: the page failed (%s)", type(exc).__name__)
            response = _message(500, "Something went wrong", TEXT_FAILED)
        for name, value in EXTRA_HEADERS.items():
            response.headers[name] = value
        if "Content-Security-Policy" not in response.headers:
            response.headers["Content-Security-Policy"] = secure_form.SETUP_CSP
        if page.https:
            response.headers["Strict-Transport-Security"] = secure_form.HSTS_VALUE
        return response

    return endpoint


def register_routes(app: Any, page: SetupPage) -> None:
    """Add the setup routes with app.custom_route, beside /consent. The SDK mounts custom routes after its
    own, so these cannot shadow /authorize, /token, /register, /revoke or /mcp."""
    for path, method, handler in ROUTES:
        app.custom_route(path, methods=[method])(_endpoint(page, handler))


def build(
    config: AuthConfig,
    store: AuthStore,
    *,
    mode: str,
    token_path: str = "",
    make_client: Optional[Callable[[str, str], Any]] = None,
    refresh_lock: Any = None,
    on_rate_limit: Optional[Callable[[], None]] = None,
    key_from_env: bool = False,
    probe_key: Optional[Callable[[str], None]] = None,
    key_ok: Optional[Callable[[str], bool]] = None,
    key_cache: Optional[str] = None,
    login_state: Optional[Callable[[], str]] = None,
    outcomes: Optional[Callable[[], garmin_notices.Outcomes]] = None,
    thread_context: Optional[Callable[[], ContextManager[Any]]] = None,
    restarter: Optional[Restarter] = None,
    clock: Callable[[], float] = time.time,
) -> SetupPage:
    """The page for this server. Derives the page's keys (slow on purpose: setup_keys), so call it once, after
    owner_auth.build() checked the owner secret against the database. Full mode needs `token_path` and
    `make_client`; key mode `probe_key` and `key_ok`."""
    if mode not in (FULL, KEY):
        raise ValueError("setup_page.build: mode must be 'full' or 'key'")
    keys = setup_keys.for_store(store, config.owner_secret)
    if restarter is None:
        restarter = Restarter(
            supervised=supervised(), tokens_at_start=mode == FULL and setup_garmin.tokens_present(token_path)
        )
    page = SetupPage(
        config=config, store=store, keys=keys, mode=mode, restarter=restarter, clock=clock, wrong=WrongSecrets(clock)
    )
    if login_state is not None:
        page.login_state = login_state
    if outcomes is not None:
        page.outcomes = outcomes
    if thread_context is not None:
        page.thread_context = thread_context
    if mode == FULL:
        if make_client is None:
            raise ValueError("setup_page.build: full mode needs make_client")
        page.login = setup_garmin.GarminLogin(
            attempts=store,
            token_path=token_path,
            make_client=make_client,
            is_owner_secret=lambda text: _same_secret(text, config.owner_secret),
            refresh_lock=refresh_lock,
            on_tokens=restarter.after_login,
            on_rate_limit=on_rate_limit,
            clock=clock,
        )
    else:
        page.key_folder = setup_keys.folder_for(config.db_path)
        page.key_from_env = key_from_env
        page.probe_key = probe_key
        page.key_cache = key_cache
        page.on_rate_limit = on_rate_limit
        if key_ok is not None:
            page.key_ok = key_ok
        _warn_key_expiry(page)
    return page


def selfcheck() -> None:
    """The Docker build check: build a throwaway sign-in database and page, serve the page from a plain
    MCPServer, and check that every setup path is routed with its method and that a key seals and opens (the
    `cryptography` package is there). No output on success, no network. Raises
    RuntimeError("setup_page selfcheck: <what>")."""
    import tempfile

    try:
        from mcp.server.mcpserver import MCPServer

        with tempfile.TemporaryDirectory(prefix="setup-page-selfcheck-") as tmp:
            config = AuthConfig(
                public_url="https://selfcheck.invalid",
                owner_secret="selfcheck-" + secrets.token_urlsafe(24),
                db_path=os.path.join(tmp, "auth.sqlite"),
            )
            store = AuthStore(config.db_path)
            try:
                keys = setup_keys.SetupKeys(setup_keys.master_key(config.owner_secret, store.setup_kdf_salt(), 1))
                probe = "selfcheck-" + secrets.token_urlsafe(24)
                if keys.unseal(keys.seal(probe)) != probe:
                    raise RuntimeError("a sealed key does not open")
                page = SetupPage(
                    config=config,
                    store=store,
                    keys=keys,
                    mode=KEY,
                    restarter=Restarter(supervised=False, tokens_at_start=False),
                )
                server = MCPServer("selfcheck")
                register_routes(server, page)
                routes = {
                    getattr(route, "path", None): set(getattr(route, "methods", None) or ())
                    for route in server.streamable_http_app().routes
                }
                wanted = {path: method for path, method, _ in ROUTES}
                if set(wanted) != set(auth_config.SETUP_PATHS):
                    raise RuntimeError("the routes and auth_config.SETUP_PATHS differ")
                missing = sorted(path for path, method in wanted.items() if method not in routes.get(path, ()))
                if missing:
                    raise RuntimeError("not routed: " + ", ".join(missing))
            finally:
                store.close()
    except RuntimeError as exc:
        raise RuntimeError(f"setup_page selfcheck: {exc}") from exc
    except Exception as exc:  # the build must fail with one clear line
        raise RuntimeError(f"setup_page selfcheck: {type(exc).__name__}: {exc}") from exc


def _warn_key_expiry(page: SetupPage) -> None:
    """One WARNING line at startup when the stored key expires within KEY_LOG_DAYS (the day the owner gave;
    key_mode's own detection from a short-lived token stays the authority)."""
    if page.key_from_env or not setup_keys.has_stored_key(page.key_folder):
        return
    expires = setup_keys.key_expires_on(page.key_folder)
    if expires is None:
        return
    today = datetime.datetime.fromtimestamp(page.clock(), datetime.timezone.utc).date()
    if (expires - today).days <= KEY_LOG_DAYS:
        log.warning(
            "setup: the Personal API key expires on %s, from the setup page; make a new key in Garmin "
            "Connect and enter it on the setup page",
            expires.isoformat(),
        )
