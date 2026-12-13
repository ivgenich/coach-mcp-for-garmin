"""Sign-in settings: the constants and the environment check.

Standard library only (it runs in `launch.py --check-config` on any Python
3.10+, before Caddy starts). owner_auth.py builds the sign-in from the
AuthConfig made here; auth_store.py keeps its records.

Sign-in is on whenever GARMIN_MCP_TRANSPORT is not stdio (the image always
serves streamable-http). The variables:

    OWNER_SECRET           required; typed on the consent page to approve a sign-in
    PUBLIC_URL             this server's public origin; default from the platform (platform_public_url):
                           https://$RAILWAY_PUBLIC_DOMAIN, $RENDER_EXTERNAL_URL or https://$FLY_APP_NAME.fly.dev
    MCP_BEARER_TOKEN       optional static header bearer for Claude Code or CI
    AUTH_DB                sqlite file for clients and tokens; default /data/auth.sqlite
    ALLOWED_REDIRECT_URIS  extra exact https:// redirect URIs, comma-separated
    ALLOWED_ORIGINS        extra browser origins allowed to call /mcp, comma-separated
    ORIGIN_CHECK           on (default) or off: the Origin check on /mcp
    SETUP_PAGE             on (default) or off: the browser setup page at /setup
    EDGE_CLIENT_IP_HEADER  the header that names the caller (effective_edge_header); default per platform

config_from_environ() never prints or returns a secret in an error line.
"""

from __future__ import annotations

import hmac
import ipaddress
import os
import re
from dataclasses import dataclass, field
from typing import FrozenSet, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit

# --- fixed values ---------------------------------------------------------------

CONSENT_PATH = "/consent"
ROOT_PRM_PATH = "/.well-known/oauth-protected-resource"
MCP_PATH = "/mcp"
# The browser setup page (setup_page.py): every path it serves. No path holds an id (Caddy answers 410 to a
# first segment of 32+ token characters), and no setup value ever travels in a query string.
SETUP_PATH = "/setup"
SETUP_POST_PATHS = (
    "/setup/signin",
    "/setup/signout",
    "/setup/signout-all",
    "/setup/garmin",
    "/setup/mfa",
    "/setup/cancel",
    "/setup/key",
)
SETUP_GET_PATHS = (SETUP_PATH, "/setup/done", "/setup/connector")
SETUP_PATHS = SETUP_GET_PATHS + SETUP_POST_PATHS
SETUP_ENV = "SETUP_PAGE"
CLAUDE_CALLBACKS = ("https://claude.ai/api/mcp/auth_callback", "https://claude.com/api/mcp/auth_callback")
# Browser origins always allowed on /mcp besides PUBLIC_URL's (Claude's web apps).
CLAUDE_ORIGINS = ("https://claude.ai", "https://claude.com")
GRANT_TYPES = ("authorization_code", "refresh_token")
VALID_SCOPES = ("offline_access",)
DEFAULT_AUTH_DB = "/data/auth.sqlite"
RAILWAY_DEPLOYMENT_VARS = (
    "RAILWAY_PROJECT_ID",
    "RAILWAY_ENVIRONMENT_ID",
    "RAILWAY_SERVICE_ID",
    "RAILWAY_DEPLOYMENT_ID",
)
# The hosting platforms the server knows by their own variables (platform()), with their names in error lines.
# Render sets RENDER=true and RENDER_SERVICE_ID (https://render.com/docs/environment-variables); Fly.io sets
# FLY_APP_NAME and FLY_MACHINE_ID on every machine (https://fly.io/docs/machines/runtime-environment/). The
# platform sets them, never a request.
PLATFORM_NAMES = {"railway": "Railway", "render": "Render", "fly": "Fly.io"}
ACCESS_TTL = 3600  # seconds
REFRESH_TTL = 30 * 86400  # from issue; every rotation issues a fresh one (sliding)
REFRESH_REUSE_GRACE = 30  # idempotent refresh replay window, seconds (memory only; SECURITY.md)
CODE_TTL = 300
PENDING_TTL = 600
MAX_SECRET_FAILURES = 3
MAX_PENDING_PER_CLIENT = 5  # past it, that client's own oldest row is deleted
MAX_CLIENTS = 200  # registered clients; past it, one is evicted or the newcomer refused (add_client)
# Global; when full, authorize() refuses. It is at least MAX_CLIENTS x
# MAX_PENDING_PER_CLIENT (evicting a client deletes its rows), so strangers'
# clients can never fill it and refuse the owner's sign-in; it only bounds the
# table if those caps change.
MAX_PENDING = MAX_CLIENTS * MAX_PENDING_PER_CLIENT
MAX_EXTRA_REDIRECTS = 10
MAX_EXTRA_ORIGINS = 10
MAX_STATE_LEN = 1024  # longer: /authorize refuses before storing
MAX_SCOPE_LEN = 512  # longer: /authorize refuses before storing
EVICT_IDLE_DAYS = 7  # eviction tier 2: idle this long

# Secret and token rules.
OWNER_SECRET_MIN, OWNER_SECRET_MAX = 32, 256
OWNER_SECRET_MIN_DISTINCT = 12
STATIC_BEARER_RE = re.compile(r"[A-Za-z0-9._~-]{32,512}")
# A hand-picked MCP_BEARER_TOKEN such as "a" * 32 or "password" * 4 skips the owner-secret page:
# refuse one with few different characters. 10, not the owner secret's 12: a 64-digit hex token
# (`openssl rand -hex 32`, deploy.sh --rotate-token) has at most 16 and has fewer than 10 about
# once in 10^12, while 12 would refuse about 1.6 in 10^7 and 16 about one in four. A shorter token
# needs 7 (STATIC_BEARER_MIN_DISTINCT_SHORT, under 64 characters): 32 hex digits (`openssl rand -hex
# 16`) have fewer than 10 different once in 10^4 (9.5 x 10^-5, verifier of final6 F3: a generated
# token refused, and a flaky test), fewer than 7 about twice in 10^10; bearer_pieces below is what
# refuses a hand-picked token of 7-9 different characters.
STATIC_BEARER_MIN_DISTINCT = 10
STATIC_BEARER_MIN_DISTINCT_SHORT = 7
STATIC_BEARER_LONG = 64  # from this length the token needs STATIC_BEARER_MIN_DISTINCT
# Different characters alone pass "0123456789" * 4 or "passwordpassword" + "password12345678" (security
# review N-3). bearer_pieces() also counts a run (aaa, abc, 321), a stretch already seen earlier in the token
# (passwordpassword) and a common password word as one piece each, case ignored: at least 16 pieces. A random
# token loses almost nothing to that: 64 hex digits keep about 62 pieces (none under 49 in 10^5 draws), 43
# token_urlsafe characters about 42, and even 32 hex digits (`openssl rand -hex 16`) about 31 (none under 21
# in 2 x 10^5), so a generated token is never refused; "Az09._~-bc" * 4 has 11, "0123456789" * 4 has 2.
STATIC_BEARER_MIN_PIECES = 16
WEAK_WORDS = (
    "password",
    "passw0rd",
    "secret",
    "token",
    "bearer",
    "admin",
    "login",
    "letmein",
    "welcome",
    "changeme",
    "qwerty",
    "asdf",
    "zxcv",
    "iloveyou",
    "monkey",
    "dragon",
    "master",
    "garmin",
    "coach",
    "test",
)
MAX_REDIRECT_LEN = 512

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")  # as urlsplit().hostname spells them

# --- the --check-config lines (launch.py prefixes "launch: config error: ") -----

ERR_A1 = (
    "PUBLIC_URL is not set and the platform names no address (RAILWAY_PUBLIC_DOMAIN on Railway, "
    "RENDER_EXTERNAL_URL on Render, FLY_APP_NAME on Fly.io): set PUBLIC_URL to this server's "
    "https origin, e.g. https://your-app.up.railway.app, or with Docker the tunnel's https://<hostname>"
)
ERR_A2 = (
    "PUBLIC_URL must start with https:// (http:// only for 127.0.0.1, localhost or [::1], "
    "and never on Railway, Render or Fly.io)"
)
ERR_A3 = "PUBLIC_URL must be an origin only (scheme, host, optional port): no path, query, fragment or user info"
ERR_A4 = (
    "OWNER_SECRET is not set: on Railway ./scripts/deploy.sh generates one; with Docker see "
    "docs/deploy-docker.md; or set 32+ random characters"
)
ERR_A5 = "OWNER_SECRET must be 32 to 256 printable ASCII characters, with no space at the start or end"
ERR_A6 = "OWNER_SECRET is too simple: use at least 12 different characters"
ERR_A7 = "OWNER_SECRET must not be the same as MCP_BEARER_TOKEN"
ERR_A8 = (
    "MCP_BEARER_TOKEN (optional) must be 32 to 512 characters of A-Z a-z 0-9 . _ ~ -, "
    "at least 7 of them different (10 from 64 characters), and not built from repeats, runs such as "
    "abc or 123, or common "
    "words: generate it, e.g. openssl rand -hex 32"
)
ERR_A9 = "AUTH_DB must be an absolute file path, e.g. /data/auth.sqlite"
ERR_A10 = "ALLOWED_REDIRECT_URIS: entry {n} must be an https:// URL with a host and no fragment or user info"
ERR_A11 = "ALLOWED_REDIRECT_URIS: at most 10 entries"
ERR_A12 = "GARMIN_MCP_TRANSPORT=sse cannot be used with the built-in sign-in: use streamable-http"
ERR_A13 = (
    "ALLOWED_ORIGINS: entry {n} must be an origin only: https:// (http:// only for 127.0.0.1, localhost "
    "or [::1], and never on Railway, Render or Fly.io), a host and an optional port, e.g. "
    "https://app.example.com"
)
ERR_A14 = "ALLOWED_ORIGINS: at most 10 entries"
ERR_A15 = "ORIGIN_CHECK must be on or off (unset means on)"
ERR_A16 = "SETUP_PAGE must be on or off (unset means on)"
# Security review S6: a warning in 1.4.1, refused from 1.4.2. The floor is MCP_BEARER_TOKEN's 16 pieces
# (bearer_pieces): every secret the project generates has about one piece per character (setup.sh and deploy.sh:
# 40 random characters in groups of 5, about 47 pieces; the Railway template: 48 letters and digits; Render's
# generateValue: a random 256-bit value; CI: openssl rand -hex 32), so only a hand-picked secret is refused.
ERR_A17 = (
    "OWNER_SECRET is easy to guess: it is built from repeats, runs such as abc or 123, or common words. "
    "Set a new one (docs/maintenance.md, Rotate the owner secret) and sign in again"
)

# EDGE_CLIENT_IP_HEADER: the header Caddy reads the caller's address from (the Caddyfile's client_ip_headers),
# which keys the sign-in and setup-page rate limits (auth_http.py). Caddy trusts that header from every peer,
# so it is safe only where the one way in is an edge that always sets it and replaces a caller's own value;
# any other header is the caller's to write, and a fresh forged value per request would get a fresh rate-limit
# bucket each time. Hence one header per platform (EDGE_DEFAULTS, used when the variable is unset) and only
# that one there (EDGE_ALLOWED, edge_header_errors):
# - Railway: X-Real-IP. Railway's edge sets it to the connecting address
#   (https://docs.railway.com/networking/public-networking/specs-and-limits), as relied on since 1.0.
# - Render: CF-Connecting-IP. Render's public edge is Cloudflare, which writes the caller's address there and
#   refuses a request that already carries one ("403 error code: 1000"). Render appends to a caller's
#   X-Forwarded-For and does not document X-Real-IP, so both are the caller's to forge there. Render does not
#   document the Cloudflare part: scripts/test-edge-ip.sh checks it on a real service.
# - Fly.io: Fly-Client-IP, "the IP address of the client from the perspective of Fly Proxy"
#   (https://fly.io/docs/networking/request-headers/). Fly does not set X-Real-IP or CF-Connecting-IP, so a
#   caller's own value would pass through untouched. Fly does not document the overwrite either: the same script
#   checks it.
# - No platform (Docker, a VPS, Coolify): X-Real-IP (Coolify's Traefik sets it) or CF-Connecting-IP (compose.yaml
#   behind a Cloudflare Tunnel, and config/edge.Caddyfile, which writes it from the peer's address). Fly-Client-IP
#   is refused there: no Fly edge writes it.
# Two limits, accepted and documented (docs/how-it-works.md, Security): the owner's own services on a platform's
# private network reach the port without the edge and can send any header; and a CDN or proxy put in front of
# the platform's edge makes every caller arrive from the CDN's few addresses, so they share buckets.
# Set but empty, Caddy would fall back to X-Forwarded-For, which the caller writes. Checked in every mode and
# transport (edge_header_errors); the value is never echoed, only one of the fixed names below.
# entrypoint.sh exports effective_edge_header() for Caddy (launch.py --check-config --print-edge-header).
EDGE_ENV = "EDGE_CLIENT_IP_HEADER"
EDGE_HEADERS = ("X-Real-IP", "CF-Connecting-IP", "Fly-Client-IP")
EDGE_DEFAULTS = {"railway": "X-Real-IP", "render": "CF-Connecting-IP", "fly": "Fly-Client-IP", None: "X-Real-IP"}
EDGE_ALLOWED = {
    "railway": ("X-Real-IP",),
    "render": ("CF-Connecting-IP",),
    "fly": ("Fly-Client-IP",),
    None: ("X-Real-IP", "CF-Connecting-IP"),
}
ERR_E1 = (
    "EDGE_CLIENT_IP_HEADER is set but empty: delete the variable (on Railway, Render and Fly.io the server "
    "picks the platform's header) or set CF-Connecting-IP (Docker Compose behind a Cloudflare Tunnel)"
)
ERR_E2 = "EDGE_CLIENT_IP_HEADER must be X-Real-IP, CF-Connecting-IP or Fly-Client-IP; the value set is none of them"
ERR_E3 = (
    "EDGE_CLIENT_IP_HEADER={header} cannot be trusted on {platform}: its edge does not overwrite that header, "
    "so a caller could forge it and get past the sign-in rate limits. Delete the variable (the server then "
    "reads {default})"
)
ERR_E4 = (
    "EDGE_CLIENT_IP_HEADER=Fly-Client-IP is only for Fly.io, and this is not a Fly.io machine (FLY_APP_NAME "
    "and FLY_MACHINE_ID are not set): delete the variable, or set CF-Connecting-IP (Docker Compose behind a "
    "Cloudflare Tunnel)"
)
ERR_P1 = (
    "the environment holds the variables of more than one platform ({names}), so the server cannot tell "
    "where it runs, which address is its own or which client-IP header to trust: remove the variables "
    "copied from the other platform"
)

# A DNS name as urlsplit() returns it (lowercase): labels of letters, digits,
# '_' and '-', joined by dots, with an optional final dot. Anything else
# (spaces, '%', unicode) is not something pydantic would keep as written.
_DNS_HOST = re.compile(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*\.?")


def auth_required(environ: Mapping[str, str]) -> bool:
    """True when the server listens on the network (any transport but stdio)."""
    return (environ.get("GARMIN_MCP_TRANSPORT") or "stdio").strip().lower() != "stdio"


@dataclass(frozen=True)
class AuthConfig:
    public_url: str  # e.g. "https://coach.example.com" (normalized, no trailing slash)
    owner_secret: str = field(repr=False)
    static_bearer: Optional[str] = field(default=None, repr=False)
    extra_redirect_uris: Tuple[str, ...] = ()
    db_path: str = DEFAULT_AUTH_DB
    extra_origins: Tuple[str, ...] = ()  # ALLOWED_ORIGINS, normalized by normal_origin()
    origin_check: bool = True  # ORIGIN_CHECK; False turns the /mcp Origin check off
    setup_page: bool = True  # SETUP_PAGE; False: every /setup route answers 404

    @property
    def resource_url(self) -> str:
        """The protected resource (RFC 8707/9728): what Claude pastes as the connector URL."""
        return self.public_url + MCP_PATH

    @property
    def consent_url(self) -> str:
        return self.public_url + CONSENT_PATH

    @property
    def allowed_origins(self) -> FrozenSet[str]:
        """The browser origins /mcp accepts: PUBLIC_URL's, Claude's web apps and ALLOWED_ORIGINS."""
        return frozenset((self.public_url,) + CLAUDE_ORIGINS + tuple(self.extra_origins))

    @property
    def host(self) -> str:
        """host[:port] of the public origin, shown on the consent page."""
        return urlsplit(self.public_url).netloc


def setup_page_on(environ: Mapping[str, str]) -> bool:
    """True unless SETUP_PAGE is off (spaces and case ignored). An invalid value counts as on here;
    config_from_environ() refuses it (ERR_A16)."""
    return (environ.get(SETUP_ENV) or "").strip().lower() != "off"


def _set(environ: Mapping[str, str], name: str) -> str:
    """The variable's value; unset counts as empty."""
    return environ.get(name) or ""


def on_railway(environ: Mapping[str, str]) -> bool:
    """True when any of Railway's deployment variables is set (non-empty)."""
    return any(_set(environ, name).strip() for name in RAILWAY_DEPLOYMENT_VARS)


def platform_matches(environ: Mapping[str, str]) -> Tuple[str, ...]:
    """Every platform whose own variables are set, in this order: Railway (any RAILWAY_DEPLOYMENT_VARS),
    Render (RENDER=true and RENDER_SERVICE_ID) and Fly.io (FLY_APP_NAME and FLY_MACHINE_ID). More than one means
    a copied environment (platform() is then None, and edge_header_errors() refuses it: ERR_P1)."""
    found = []
    if on_railway(environ):
        found.append("railway")
    if _set(environ, "RENDER").strip() == "true" and _set(environ, "RENDER_SERVICE_ID").strip():
        found.append("render")
    if _set(environ, "FLY_APP_NAME").strip() and _set(environ, "FLY_MACHINE_ID").strip():
        found.append("fly")
    return tuple(found)


def platform(environ: Mapping[str, str]) -> Optional[str]:
    """ "railway", "render", "fly", or None: no platform (Docker, a VPS) or more than one (never a guess)."""
    found = platform_matches(environ)
    return found[0] if len(found) == 1 else None


def on_platform(environ: Mapping[str, str]) -> bool:
    """True on any hosting platform, or when more than one is named: plain http:// is refused there."""
    return bool(platform_matches(environ))


def platform_public_url(environ: Mapping[str, str]) -> str:
    """The address the platform gives this service, for an unset PUBLIC_URL, or "": https://$RAILWAY_PUBLIC_DOMAIN
    on Railway or with no platform (as before 1.2.3), $RENDER_EXTERNAL_URL on Render (already https://<name>.
    onrender.com), https://$FLY_APP_NAME.fly.dev on Fly.io (Fly's default host: no Fly variable names the public
    host, and a custom domain needs PUBLIC_URL). Only the platform sets these, never a request; the caller still
    checks the result as any PUBLIC_URL (_origin)."""
    found = platform_matches(environ)
    if len(found) > 1:
        return ""
    where = found[0] if found else None
    if where == "render":
        return _set(environ, "RENDER_EXTERNAL_URL").strip()
    if where == "fly":
        return f"https://{_set(environ, 'FLY_APP_NAME').strip()}.fly.dev"
    domain = _set(environ, "RAILWAY_PUBLIC_DOMAIN").strip()
    return "https://" + domain if domain else ""


def effective_edge_header(environ: Mapping[str, str]) -> str:
    """The header Caddy reads the caller from: EDGE_CLIENT_IP_HEADER when it is one of EDGE_HEADERS, else the
    platform's default (EDGE_DEFAULTS; X-Real-IP with no platform). edge_header_errors() decides whether the
    server may start with it; this only names it, and always one of EDGE_HEADERS."""
    value = (environ.get(EDGE_ENV) or "").strip()
    if value in EDGE_HEADERS:
        return value
    return EDGE_DEFAULTS[platform(environ)]


def edge_header_errors(environ: Mapping[str, str]) -> List[str]:
    """[] or one error line: ERR_P1 (more than one platform), or EDGE_CLIENT_IP_HEADER's (ERR_E1-ERR_E4); the
    variable's value is never in the line.

    Pure, standard library only. Surrounding spaces are ignored; the header names must be spelled exactly.
    """
    found = platform_matches(environ)
    if len(found) > 1:
        return [ERR_P1.format(names=", ".join(PLATFORM_NAMES[p] for p in found))]
    if EDGE_ENV not in environ:
        return []
    value = (environ.get(EDGE_ENV) or "").strip()
    if not value:
        return [ERR_E1]
    if value not in EDGE_HEADERS:
        return [ERR_E2]
    where = found[0] if found else None
    if value in EDGE_ALLOWED[where]:
        return []
    if where is None:
        return [ERR_E4]
    return [ERR_E3.format(header=value, platform=PLATFORM_NAMES[where], default=EDGE_DEFAULTS[where])]


def _ipv6_host(hostname: str) -> str:
    """ "[address]" for a bracketed IPv6 host, compressed and lowercase. Raises ValueError for anything else,
    an IPv6 zone id ("%eth0") too: urlsplit lowercases only the address before it, no browser sends one (the URL
    standard has none), and a zone id means nothing to another computer."""
    if "%" in hostname:
        raise ValueError("an IPv6 zone id")
    return "[" + ipaddress.IPv6Address(hostname).compressed + "]"


def _origin(raw: str, environ: Mapping[str, str]) -> Tuple[Optional[str], List[str]]:
    """(normalized origin, errors) for a PUBLIC_URL value. A2 and A3 are
    checked separately, so one value can give both lines."""
    errors = []
    try:
        parts = urlsplit(raw)
        hostname = parts.hostname or ""
    except ValueError:  # for example an unclosed "[" in the host
        return None, [ERR_A3] if raw.lower().startswith("https://") else [ERR_A2, ERR_A3]

    scheme = parts.scheme
    if not (scheme == "https" or (scheme == "http" and hostname in LOOPBACK_HOSTS and not on_platform(environ))):
        errors.append(ERR_A2)

    host = None
    if "@" not in parts.netloc and hostname:
        if parts.netloc.startswith("["):
            try:
                host = _ipv6_host(hostname)
            except ValueError:
                host = None
        elif _DNS_HOST.fullmatch(hostname):
            host = hostname
    try:
        port = parts.port
    except ValueError:  # not a number, or out of range
        port, host = None, None
    if port == 0:
        host = None
    if host is None or parts.path not in ("", "/") or parts.query or parts.fragment or "#" in raw or "?" in raw:
        errors.append(ERR_A3)
    if errors:
        return None, errors

    default_port = {"https": 443, "http": 80}[scheme]
    suffix = f":{port}" if port is not None and port != default_port else ""
    return f"{scheme}://{host}{suffix}", []


def normal_origin(raw: str) -> Optional[str]:
    """An Origin header value or an ALLOWED_ORIGINS entry as scheme://host[:port], lowercase, without a
    default port (the same spelling as PUBLIC_URL), or None when it is not an http(s) origin ("null", a
    path, user info, a bad port). A single trailing "/" is accepted. Pure; never raises."""
    if not raw or len(raw) > MAX_REDIRECT_LEN or any(ch <= " " or ch == "\x7f" for ch in raw):
        return None
    try:
        parts = urlsplit(raw)
        hostname = parts.hostname or ""
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or "@" in parts.netloc or not hostname or port == 0:
        return None
    if parts.path not in ("", "/") or parts.query or parts.fragment or "?" in raw or "#" in raw:
        return None
    if parts.netloc.startswith("["):
        try:
            host = _ipv6_host(hostname)
        except ValueError:
            return None
    elif _DNS_HOST.fullmatch(hostname):
        host = hostname
    else:
        return None
    suffix = f":{port}" if port is not None and port != {"https": 443, "http": 80}[parts.scheme] else ""
    return f"{parts.scheme}://{host}{suffix}"


def _loopback_http_ok(origin: str, environ: Mapping[str, str]) -> bool:
    """True for an http:// origin on a loopback host (127.0.0.1, localhost, [::1]) off every platform: the rule
    PUBLIC_URL follows (_origin)."""
    try:
        hostname = urlsplit(origin).hostname or ""
    except ValueError:
        return False
    return hostname in LOOPBACK_HOSTS and not on_platform(environ)


# _owner_value_errors and owner_value_warnings return fixed lines only. Their names leave out "secret": CodeQL's
# clear-text logging query reads a call so named as the secret itself (code-scanning alerts #50-#52).
def _owner_value_errors(secret: str) -> List[str]:
    if not secret:
        return [ERR_A4]
    printable_ascii = all(" " <= ch <= "~" for ch in secret)
    if not (OWNER_SECRET_MIN <= len(secret) <= OWNER_SECRET_MAX) or not printable_ascii or secret != secret.strip():
        return [ERR_A5]
    if len(set(secret)) < OWNER_SECRET_MIN_DISTINCT:
        return [ERR_A6]
    if bearer_pieces(secret) < STATIC_BEARER_MIN_PIECES:
        return [ERR_A17]
    return []


def owner_value_warnings(environ: Mapping[str, str]) -> List[str]:
    """Always []: 1.4.1 warned here about a guessable OWNER_SECRET; from 1.4.2 config_from_environ refuses it
    (ERR_A17). launch.py still calls this at start and in --check-config, so it stays."""
    del environ
    return []


def _redirect_ok(uri: str) -> bool:
    """An ALLOWED_REDIRECT_URIS entry: https, a host, no fragment, no user info."""
    if len(uri) > MAX_REDIRECT_LEN or "#" in uri or any(ch <= " " or ch == "\x7f" for ch in uri):
        return False
    try:
        parts = urlsplit(uri)
        hostname = parts.hostname
        port = parts.port
    except ValueError:
        return False
    return parts.scheme == "https" and bool(hostname) and "@" not in parts.netloc and port != 0


def bearer_pieces(token: str) -> int:
    """How many pieces the token falls into when, case ignored, a run of 3+ characters that step by the same
    -1, 0 or +1 (aaa, abc, 987), a stretch of 3+ characters that already occurs earlier in the token (overlap
    allowed: "abab" + "abab" is "ab", then one repeat) and a WEAK_WORDS word each count as one piece, longest
    first; every other character is a piece of its own. Pure, linear in the pieces times the token's length."""
    t = token.lower()
    n, i, pieces = len(t), 0, 0
    while i < n:
        best = 1
        if i + 2 < n:
            step = ord(t[i + 1]) - ord(t[i])
            if -1 <= step <= 1:
                j = i + 1
                while j + 1 < n and ord(t[j + 1]) - ord(t[j]) == step:
                    j += 1
                best = max(best, j - i + 1)
        for start in range(i):
            k = 0
            while i + k < n and t[start + k] == t[i + k]:
                k += 1
            best = max(best, k)
        for word in WEAK_WORDS:
            if t.startswith(word, i):
                best = max(best, len(word))
        i += best if best >= 3 else 1
        pieces += 1
    return pieces


def bearer_min_distinct(token: str) -> int:
    """The different characters a token of this length needs (STATIC_BEARER_MIN_DISTINCT from
    STATIC_BEARER_LONG characters, else STATIC_BEARER_MIN_DISTINCT_SHORT)."""
    return STATIC_BEARER_MIN_DISTINCT if len(token) >= STATIC_BEARER_LONG else STATIC_BEARER_MIN_DISTINCT_SHORT


def static_bearer_ok(token: str) -> bool:
    """A8: the alphabet and length, bearer_min_distinct different characters, STATIC_BEARER_MIN_PIECES pieces
    (bearer_pieces)."""
    return (
        STATIC_BEARER_RE.fullmatch(token) is not None
        and len(set(token)) >= bearer_min_distinct(token)
        and bearer_pieces(token) >= STATIC_BEARER_MIN_PIECES
    )


def config_from_environ(environ: Mapping[str, str]) -> Tuple[Optional[AuthConfig], List[str]]:
    """Pure: no file system, no network, never raises for a bad value. (config, []) or (None, errors).

    Error order: A12, A1-A3, A4-A7 (A17 with A4-A6), A8, A9, A10-A11, A13-A14, A15, A16. No error line contains
    the text of OWNER_SECRET or MCP_BEARER_TOKEN.
    """
    errors: List[str] = []

    if (_set(environ, "GARMIN_MCP_TRANSPORT")).strip().lower() == "sse":
        errors.append(ERR_A12)

    raw_url = _set(environ, "PUBLIC_URL").strip() or platform_public_url(environ)
    public_url = None
    if not raw_url:
        errors.append(ERR_A1)
    else:
        public_url, url_errors = _origin(raw_url, environ)
        errors += url_errors

    secret = _set(environ, "OWNER_SECRET")
    value_errors = _owner_value_errors(secret)
    static = _set(environ, "MCP_BEARER_TOKEN") or None  # an empty value counts as unset
    static_ok = static is None or static_bearer_ok(static)
    errors += value_errors
    if not value_errors and static is not None and static_ok:
        # Both are printable ASCII here, so compare_digest takes them as str.
        if hmac.compare_digest(secret, static):
            errors.append(ERR_A7)
    if not static_ok:
        errors.append(ERR_A8)

    db_path = _set(environ, "AUTH_DB")
    if not db_path.strip():
        db_path = DEFAULT_AUTH_DB
    elif (
        db_path != db_path.strip()
        or "\x00" in db_path
        or not os.path.isabs(db_path)
        or db_path.endswith("/")
        or os.path.basename(db_path) in ("", ".", "..")
    ):
        errors.append(ERR_A9)

    extra = tuple(u.strip() for u in _set(environ, "ALLOWED_REDIRECT_URIS").split(",") if u.strip())
    for n, uri in enumerate(extra, 1):
        if not _redirect_ok(uri):
            errors.append(ERR_A10.format(n=n))
    if len(extra) > MAX_EXTRA_REDIRECTS:
        errors.append(ERR_A11)

    origins = []
    raw_origins = [u.strip() for u in _set(environ, "ALLOWED_ORIGINS").split(",") if u.strip()]
    for n, raw in enumerate(raw_origins, 1):
        origin = normal_origin(raw)
        if origin is not None and origin.startswith("http://") and not _loopback_http_ok(origin, environ):
            origin = None  # PUBLIC_URL's rule: plain http only on this machine, never on a platform
        if origin is None:
            errors.append(ERR_A13.format(n=n))
        elif origin not in origins:
            origins.append(origin)
    if len(raw_origins) > MAX_EXTRA_ORIGINS:
        errors.append(ERR_A14)

    check = _set(environ, "ORIGIN_CHECK").strip().lower()
    if check not in ("", "on", "off"):
        errors.append(ERR_A15)

    if _set(environ, SETUP_ENV).strip().lower() not in ("", "on", "off"):
        errors.append(ERR_A16)

    if errors or public_url is None:  # _origin() gives no origin only with an error
        return None, errors
    return AuthConfig(
        public_url=public_url,
        owner_secret=secret,
        static_bearer=static,
        extra_redirect_uris=extra,
        db_path=db_path,
        extra_origins=tuple(origins),
        origin_check=check != "off",
        setup_page=setup_page_on(environ),
    ), []
