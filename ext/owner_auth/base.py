"""owner_auth's constants and small helpers: the limits, the redirect help, the registration bucket, the
constant-time secret compare, URL normalising and the approved scopes."""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import unicodedata
from contextvars import ContextVar
from typing import Any, Awaitable, Callable, FrozenSet, List, Optional, Tuple
from urllib.parse import urlsplit

from pydantic import AnyHttpUrl, AnyUrl, ValidationError
from starlette.requests import Request
from starlette.responses import Response

import auth_config
import feature_config
import secure_form
from auth_config import AuthConfig
from plan_confirm import WRITE_SCOPE


log = logging.getLogger("garmin_ext.auth")
# A custom route's handler (Starlette's request in, its response out).
Endpoint = Callable[[Request], Awaitable[Response]]
SUBJECT = "owner"
STATIC_CLIENT_ID = "static-bearer"

REGISTRATION_MAX_BODY = 65536
CONSENT_MAX_BODY = 8192
CONSENT_MAX_FIELDS = 10
CLIENT_NAME_MAX = 80
LOG_VALUE_MAX = 120
REPLAY_MAX_ENTRIES = 1024
CONSENT_COOKIE_HOST = "__Host-coach_consent"  # https: pinned to this exact host, Secure, no Domain
CONSENT_COOKIE_LOCAL = "coach_consent"  # a loopback http PUBLIC_URL only
LOOPBACK_URL_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]"})  # as pydantic spells them

REDIRECT_HELP = (
    "allowed: the claude.ai or claude.com callback, ALLOWED_REDIRECT_URIS, "
    "or http://127.0.0.1|localhost|[::1] on any port"
)
REDIRECT_NO_LONGER_ALLOWED = "redirect_uri is registered but no longer allowed; " + REDIRECT_HELP
CONSENT_CSP = secure_form.CONSENT_CSP  # no form-action: the approval redirects to the app's callback
SELFCHECK_PATHS = (
    "/authorize",
    "/token",
    "/register",
    "/revoke",
    "/.well-known/oauth-authorization-server",
    "/.well-known/oauth-protected-resource/mcp",
    auth_config.MCP_PATH,
    auth_config.CONSENT_PATH,
    auth_config.ROOT_PRM_PATH,
)

_S256_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")

# The address bucket of the caller of the POST /register being handled (auth_http.eviction_key of client_ip: an
# IPv4 address, an IPv6 /48, where the /register rate limit counts a /64): RegistrationFilter sets it around the
# SDK's handler, and register_client, which the SDK calls without the request, stores it with the client. None
# outside a registration.
REGISTRATION_BUCKET: ContextVar[Optional[str]] = ContextVar("registration_bucket", default=None)


# --- small helpers ------------------------------------------------------------------


def _same_secret(given: str, expected: str) -> bool:
    """Constant-time compare. Digests, because hmac.compare_digest refuses a str with
    non-ASCII characters (Starlette decodes headers as latin-1)."""
    return hmac.compare_digest(
        hashlib.sha256(given.encode("utf-8", "surrogateescape")).digest(),
        hashlib.sha256(expected.encode("utf-8")).digest(),
    )


def _canonical(value: Optional[str]) -> Optional[str]:
    """The URL form the SDK's audience check compares (bearer_auth.py), or None."""
    try:
        return str(AnyHttpUrl(value or "")).removesuffix("/")
    except (ValidationError, ValueError, TypeError):
        return None


def _split(scopes: Optional[str]) -> List[str]:
    return scopes.split() if scopes else []


def _is_loopback(url: AnyUrl) -> bool:
    return url.scheme == "http" and (url.host or "").lower() in LOOPBACK_URL_HOSTS


def _loopback_key(url: AnyUrl) -> Tuple[Any, ...]:
    # Everything but the port. A registered "http://localhost" has an empty path
    # and a requested "http://localhost:5555" has "/": the same here.
    return (url.scheme, (url.host or "").lower(), url.path or "/", url.query, url.fragment, url.username, url.password)


def _normal(url: Any) -> Optional[str]:
    """A URL in pydantic's default spelling, where an empty path is "/", or None.
    The SDK's client model keeps a registered "https://app.example.com" without
    the "/", while /authorize and /token parse the requested one with it."""
    try:
        return str(AnyUrl(str(url)))
    except ValidationError:
        return None


def _host_of(uri: str) -> str:
    """host[:port] of a URL, never its user info: for logs and the consent page."""
    try:
        return urlsplit(uri).netloc.rpartition("@")[2] or "?"
    except ValueError:
        return "?"


def _plain(text: str, limit: int) -> str:
    """Untrusted text for one line: control and format characters (newlines, bidi
    overrides) become spaces, runs of spaces collapse, cut to `limit` characters."""
    cleaned = "".join(" " if unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") else ch for ch in text)
    return " ".join(cleaned.split())[:limit]


def _shown_name(name: Any) -> str:
    return _plain(name, CLIENT_NAME_MAX) if isinstance(name, str) and name.strip() else "unnamed"


def _cut(value: Any) -> str:
    text = repr(value)
    return text if len(text) <= LOG_VALUE_MAX else text[: LOG_VALUE_MAX - 3] + "..."


def _exact_redirects(config: AuthConfig) -> FrozenSet[str]:
    """The exact https redirect URIs, in pydantic's spelling (case, default port)."""
    allowed = set()
    for n, uri in enumerate(auth_config.CLAUDE_CALLBACKS + tuple(config.extra_redirect_uris), 1):
        try:
            allowed.add(str(AnyUrl(uri)))
        except ValidationError:
            # auth_config checked the shape; pydantic is stricter about hosts.
            log.warning(
                "sign-in: ALLOWED_REDIRECT_URIS entry %d is not a valid URL; ignored",
                n - len(auth_config.CLAUDE_CALLBACKS),
            )
    return frozenset(allowed)


def _plan_writes_on() -> bool:
    return bool(feature_config.load().plan_writes)


def approved_scopes(requested: str, write_ticked: bool) -> str:
    """The scopes a code gets on approval: what the client asked for, never plan:write,
    plus plan:write when the owner ticked the calendar box on a page that offered it."""
    kept = [s for s in _split(requested) if s != WRITE_SCOPE]
    if write_ticked:
        kept.append(WRITE_SCOPE)
    return " ".join(kept)
